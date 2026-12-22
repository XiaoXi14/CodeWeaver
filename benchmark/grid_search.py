#!/usr/bin/env python3
"""
在 val 集上对 (tau, k) 做网格搜索。

流程：
  1. 检索预演（不跑 Agent）：每道 val 题的查询只改写一次（缓存），用最大的 k、tau=-1 取出
     候选记忆及相似度。之后每组 (tau, k) 命中哪些记忆可以直接算出来，结果是确定的。
  2. 合并等价组：两组参数如果让每道题拿到的记忆完全一样，Agent 的输入就完全一样，
     只需要跑一次。所有题都没命中的组，等价于无记忆 baseline。
     ——这是精确等价，不是近似指标。
  3. 生成补丁：baseline 和每个等价组各跑 --repeats 次，可并行。
  4. 判分（需要 swebench-eval 环境的 python，通过 --eval-python 指定）。
  5. 汇总：每组参数的平均解决率、最差/最好一次、平均轮数和 token。

用法（code-agent 环境）：
    HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/grid_search.py \
        --bank memory/bank/baseline_train_r1 --taus 0.45 0.50 0.55 0.60 --ks 1 2 3 4 --repeats 2

    # 只看预演结果（各组命中情况与等价分组），不跑 Agent：
    python benchmark/grid_search.py --bank memory/bank/baseline_train_r1 --dry-run

输出：benchmark/runs/grid_<name>/summary.json，并打印汇总表
"""

import argparse
import itertools
import json
import os
import statistics as st
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
ROOT = BENCH_DIR.parent
sys.path.insert(0, str(ROOT))

EVAL_PYTHON = str(Path.home() / "miniconda3/envs/swebench-eval/bin/python")


def preview(bank, split, ks, mode):
    """每道题：缓存的查询 + 最多 max(k) 条候选记忆（id、余弦相似度、BM25、来源时间），按余弦降序。"""
    from config import Config
    from memory.extract import make_client
    from memory.query_cache import get_query, load_cache
    from memory.store import MemoryStore

    store = MemoryStore.load(bank)
    cfg = Config.resolve()
    llm = make_client(cfg["api_key"], cfg["base_url"])
    cache = load_cache()
    tasks = [json.loads(l) for l in (BENCH_DIR / "data" / "django" / f"{split}.jsonl").open(encoding="utf-8")]
    cands = {}
    for t in tasks:
        q = get_query(llm, "deepseek-flash", t, cache)
        hits = store.search(q, tau=-1.0, k=max(ks), mode=mode)
        hits.sort(key=lambda h: h["score"], reverse=True)   # 先按余弦排，方便模拟 Top-K
        cands[t["instance_id"]] = [h for h in hits if (h["source_created_at"] or "") < t["created_at"]]
    return cands


def injected(cands, tau, k, mode):
    """某组参数下每道题注入的记忆 id 及顺序，规则与 MemoryStore.search 一致：
    先按余弦取 Top-K，再过滤 tau；hybrid 再按 BM25（同分看余弦）重排。顺序会改变 prompt，所以也算进签名。"""
    sig = []
    for iid, hs in sorted(cands.items()):
        chosen = [h for h in hs[:k] if h["score"] >= tau]
        if mode == "hybrid":
            chosen.sort(key=lambda h: (h["bm25"], h["score"]), reverse=True)
        sig.append((iid, tuple(h["id"] for h in chosen)))
    return tuple(sig)


def run_cmd(cmd, log):
    env = dict(os.environ)
    with open(log, "w", encoding="utf-8") as f:
        return subprocess.run(cmd, stdout=f, stderr=subprocess.STDOUT, env=env).returncode


def generate(run_id, split, bank=None, tau=None, k=None, model_name="coding-agent-baseline", mode="dense"):
    cmd = [sys.executable, str(BENCH_DIR / "run_baseline.py"), "--split", split,
           "--run-id", run_id, "--model-name", model_name]
    if bank:
        cmd += ["--memory-bank", str(bank), "--tau", str(tau), "--k", str(k), "--retrieval", mode]
    # 跑两遍：第二遍补做第一遍里的基础设施故障（已完成的题会被跳过）
    for _ in range(2):
        run_cmd(cmd, BENCH_DIR / "runs" / f"{run_id}.gen.log")


def evaluate(run_id):
    run_cmd([EVAL_PYTHON, str(BENCH_DIR / "evaluate.py"), "--run-id", run_id, "--max-workers", "2"],
            BENCH_DIR / "runs" / f"{run_id}.eval.log")


def summarize_run(run_id, model_name):
    report = BENCH_DIR / "eval" / f"{model_name}.{run_id}.json"
    stats_path = BENCH_DIR / "runs" / run_id / "stats.jsonl"
    if not report.exists() or not stats_path.exists():
        return None
    rep = json.loads(report.read_text())
    stats = [json.loads(l) for l in stats_path.open(encoding="utf-8")]
    return {"run_id": run_id, "resolved": len(rep["resolved_ids"]), "total": len(stats),
            "iterations": st.mean(s["iterations"] for s in stats),
            "prompt_tokens": st.mean(s["prompt_tokens"] for s in stats)}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bank", required=True)
    p.add_argument("--split", default="val")
    p.add_argument("--taus", type=float, nargs="+", default=[0.45, 0.50, 0.55, 0.60])
    p.add_argument("--ks", type=int, nargs="+", default=[1, 2, 3, 4])
    p.add_argument("--repeats", type=int, default=2)
    p.add_argument("--parallel", type=int, default=3, help="同时跑几个 run（DeepSeek 并发限制很宽）")
    p.add_argument("--name", default="val", help="本次网格搜索的名字，用于 run_id 前缀")
    p.add_argument("--retrieval", choices=["dense", "hybrid"], default="dense")
    p.add_argument("--no-baseline", action="store_true", help="不跑 baseline，只比较各组记忆参数之间的高低")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    cands = preview(args.bank, args.split, args.ks, args.retrieval)

    # 候选相似度分布：帮助判断网格的 tau 是否落在有区分度的区间
    top1 = sorted((hs[0]["score"] for hs in cands.values() if hs), reverse=True)
    print(f"{len(cands)} 题，top-1 相似度：最高 {top1[0]:.3f}，中位数 {st.median(top1):.3f}，最低 {top1[-1]:.3f}")

    groups = {}   # 注入签名 → 参数列表
    for tau, k in itertools.product(args.taus, args.ks):
        groups.setdefault(injected(cands, tau, k, args.retrieval), []).append((tau, k))
    baseline_sig = injected(cands, 2.0, max(args.ks), args.retrieval)   # tau=2 永远不会命中
    print(f"\n{len(args.taus) * len(args.ks)} 组参数 → {len(groups)} 个等价组")
    plan = []
    for sig, configs in groups.items():
        n_tasks = sum(bool(ids) for _, ids in sig)
        n_mem = sum(len(ids) for _, ids in sig)
        tag = "（= baseline）" if sig == baseline_sig else ""
        print(f"  {configs}：{n_tasks} 题有命中，共注入 {n_mem} 条{tag}")
        if sig != baseline_sig:
            tau, k = configs[0]
            plan.append({"configs": configs, "tau": tau, "k": k,
                         "runs": [f"grid_{args.name}_{args.retrieval}_t{tau}_k{k}_r{r}" for r in range(1, args.repeats + 1)]})
    baseline_runs = [f"baseline_{args.split}_r{r}" for r in range(1, args.repeats + 1)]
    if args.dry_run:
        return

    jobs = [] if args.no_baseline else [(r, None, None, None, "coding-agent-baseline") for r in baseline_runs]
    jobs += [(r, args.bank, g["tau"], g["k"], "coding-agent-memory") for g in plan for r in g["runs"]]
    # baseline 已经跑过（判分报告存在）就跳过，dense 和 hybrid 两次网格搜索共用同一组 baseline
    jobs = [j for j in jobs
            if not (BENCH_DIR / "eval" / f"{j[4]}.{j[0]}.json").exists()]
    print(f"\n共 {len(jobs)} 个 run，并行 {args.parallel}")
    with ThreadPoolExecutor(args.parallel) as pool:
        list(pool.map(lambda j: generate(j[0], args.split, j[1], j[2], j[3], j[4], args.retrieval), jobs))
    for j in jobs:                      # 判分顺序进行，避免同时拉太多镜像
        evaluate(j[0])
        print(f"判分完成 {j[0]}", flush=True)

    rows = []
    def add(configs, runs, model_name):
        res = [summarize_run(r, model_name) for r in runs]
        res = [x for x in res if x]
        if not res:
            return
        rates = [x["resolved"] / x["total"] for x in res]
        rows.append({"configs": configs, "runs": [x["run_id"] for x in res],
                     "resolved_mean": round(st.mean(rates), 4), "resolved_min": round(min(rates), 4),
                     "resolved_max": round(max(rates), 4),
                     "iterations_mean": round(st.mean(x["iterations"] for x in res), 2),
                     "prompt_tokens_mean": round(st.mean(x["prompt_tokens"] for x in res))})
    add(groups.get(baseline_sig, []) + [("baseline", 0)], baseline_runs, "coding-agent-baseline")
    for g in plan:
        add(g["configs"], g["runs"], "coding-agent-memory")

    out = BENCH_DIR / "runs" / f"grid_{args.name}_{args.retrieval}_summary.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2))
    print(f"\n{'参数组':<40} {'平均解决率':>8} {'最差':>6} {'最好':>6} {'轮数':>6} {'输入token':>10}")
    for r in sorted(rows, key=lambda r: -r["resolved_mean"]):
        print(f"{str(r['configs'])[:40]:<40} {r['resolved_mean']:>8.1%} {r['resolved_min']:>6.1%} "
              f"{r['resolved_max']:>6.1%} {r['iterations_mean']:>6.1f} {r['prompt_tokens_mean']/1e3:>9.0f}k")
    print(f"\n汇总已保存：{out}")


if __name__ == "__main__":
    main()
