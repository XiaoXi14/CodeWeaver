#!/usr/bin/env python3
"""
无记忆 baseline：让 CodingAgent 依次处理 SWE-bench 题目，生成补丁。

每道题的隔离措施：
  1. 新工作区：从 base_commit 导出代码到全新目录，重新 git init。
     不直接在原仓库 checkout，是因为原仓库里有 base_commit 之后的提交，
     Agent 用 `git log --all` 就能看到官方修复，造成泄题。
  2. 新进程：agent_worker.py 每题启动一个子进程，对话历史和状态随进程结束消失。
  3. 只给 problem_statement，不给 hints_text；禁用 WebFetch / WebSearch。

用法：
  # 国内 clone GitHub 需要代理（只对本次命令生效）
  HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/run_baseline.py \
      --repo django/django --limit 30 --run-id baseline_r1

  # 推荐：跑 django 清洗后的 test 切分（先运行 data_prep/clean_django.py）
  HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/run_baseline.py --split test --run-id baseline_test_r1

  # 只跑指定题目
  python benchmark/run_baseline.py --instance-ids django__django-11099 --run-id try1

输出（benchmark/runs/<run_id>/）：
  preds.jsonl               swebench 判分格式：{"instance_id", "model_name_or_path", "model_patch"}
  stats.jsonl               每题一行：轮数、工具调用、token、耗时、结束原因
  instances/<id>/           每题的 trajectory.json、stats.json、patch.diff、worker.log
支持断点续跑：已经在 stats.jsonl 里的题目会跳过。
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
DATA_DIR = BENCH_DIR / "data"
REPO_CACHE = BENCH_DIR / "repos"          # 每个仓库只 clone 一次
WORKSPACES = BENCH_DIR / "workspaces"     # 每题一个临时工作区
RUNS_DIR = BENCH_DIR / "runs"

GIT_ID = ["-c", "user.name=bench", "-c", "user.email=bench@local"]


def git(args, cwd, **kw):
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, **kw)


def load_instances(subset, repo, instance_ids, limit, split=None):
    # --split 优先：读 data_prep/clean_django.py 产出的 django 清洗后切分
    path = DATA_DIR / "django" / f"{split}.jsonl" if split else DATA_DIR / f"swebench_{subset}.jsonl"
    if not path.exists():
        sys.exit(f"找不到 {path}，请先运行 data_prep/clean_django.py")
    rows = [json.loads(line) for line in path.open(encoding="utf-8")]  # 已按 (repo, created_at) 排序
    if instance_ids:
        wanted = set(instance_ids)
        rows = [r for r in rows if r["instance_id"] in wanted]
    elif repo:
        rows = [r for r in rows if r["repo"] == repo]
    return rows[:limit] if limit else rows


def ensure_repo(repo):
    """仓库缓存：只 clone 一次。这里有完整历史，绝不能直接给 Agent 用。"""
    dest = REPO_CACHE / repo.replace("/", "__")
    if not dest.exists():
        REPO_CACHE.mkdir(parents=True, exist_ok=True)
        print(f"clone {repo} ...", flush=True)
        subprocess.run(["git", "clone", "--quiet", f"https://github.com/{repo}.git", str(dest)],
                       check=True)
    return dest


def make_workspace(repo_dir, base_commit, instance_id, run_id):
    """把 base_commit 的代码导出到全新目录，并只保留一个初始提交。
    目录按 run_id 区分：网格搜索并行跑多组参数时，同一道题不会抢同一个目录。"""
    ws = WORKSPACES / run_id / instance_id
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    archive = subprocess.Popen(["git", "archive", base_commit], cwd=repo_dir, stdout=subprocess.PIPE)
    subprocess.run(["tar", "-x", "-C", str(ws)], stdin=archive.stdout, check=True)
    if archive.wait() != 0:
        raise RuntimeError(f"git archive {base_commit} failed")
    git(["init", "--quiet"], ws)
    git(["add", "-A"], ws)
    git([*GIT_ID, "commit", "--quiet", "-m", "base"], ws)
    return ws


def extract_patch(ws):
    """Agent 的全部改动（含新建文件）相对初始提交的 diff。"""
    git(["add", "-A"], ws)
    return git(["diff", "--cached", "HEAD"], ws).stdout


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--subset", choices=["verified", "lite"], default="verified")
    parser.add_argument("--split", choices=["train", "val", "test"],
                        help="跑 django 清洗后的某个切分（推荐），优先于 --subset/--repo")
    parser.add_argument("--repo", help="只跑某个仓库，例如 django/django")
    parser.add_argument("--instance-ids", nargs="*", help="只跑指定题目")
    parser.add_argument("--limit", type=int, help="最多跑几题（按时间顺序取前 N 题）")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--model-name", default="coding-agent-baseline",
                        help="写进 preds.jsonl 的 model_name_or_path")
    parser.add_argument("--max-iterations", type=int, default=50)
    parser.add_argument("--timeout", type=int, default=1800, help="每题最长秒数")
    parser.add_argument("--keep-workspace", action="store_true", help="跑完保留工作区，便于排查")
    # —— 记忆组参数：不传 --memory-bank 就是无记忆 baseline ——
    parser.add_argument("--memory-bank", help="记忆库目录，例如 memory/bank/baseline_train_r1")
    parser.add_argument("--tau", type=float, default=0.5, help="余弦相似度阈值")
    parser.add_argument("--k", type=int, default=3, help="Top-K")
    parser.add_argument("--query-mode", choices=["rewrite", "raw"], default="rewrite",
                        help="rewrite：先把 issue 改写成 problem+context 再检索；raw：直接用 issue 前 2000 字")
    parser.add_argument("--retrieval", choices=["dense", "hybrid"], default="dense",
                        help="dense：problem+context 一个向量；hybrid：problem 向量召回 + context BM25 重排")
    args = parser.parse_args()

    instances = load_instances(args.subset, args.repo, args.instance_ids, args.limit, args.split)
    if not instances:
        sys.exit("没有匹配的题目")

    # 记忆库和改写用的 LLM 客户端只加载一次，检索在主进程里完成，结果写进题目文件交给 worker
    retriever = None
    if args.memory_bank:
        sys.path.insert(0, str(BENCH_DIR.parent))
        from config import Config
        from memory.extract import make_client
        from memory.query_cache import get_query, load_cache
        from memory.store import MemoryStore
        store = MemoryStore.load(args.memory_bank)
        resolved_cfg = Config.resolve()
        llm = make_client(resolved_cfg["api_key"], resolved_cfg["base_url"])
        query_cache = load_cache()

        def retriever(inst):
            if args.query_mode == "rewrite":
                query = get_query(llm, "deepseek-flash", inst, query_cache)   # 每题只改写一次
            else:   # raw：不改写，issue 前 2000 字当 problem，没有 context
                query = {"problem": inst["problem_statement"][:2000], "context": []}
            hits = store.search(query, args.tau, args.k, mode=args.retrieval)
            # 防穿越兜底：只用比当前题目更早的题目产生的记忆
            hits = [h for h in hits if (h["source_created_at"] or "") < inst["created_at"]]
            return {"query": query, "retrieval": args.retrieval, "hits": hits}
        print(f"记忆库 {args.memory_bank}：{len(store.memories)} 条，tau={args.tau} k={args.k} "
              f"query_mode={args.query_mode} retrieval={args.retrieval}")

    run_dir = RUNS_DIR / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    preds_path, stats_path = run_dir / "preds.jsonl", run_dir / "stats.jsonl"
    done = set()
    if stats_path.exists():
        done = {json.loads(l)["instance_id"] for l in stats_path.open(encoding="utf-8")}

    print(f"共 {len(instances)} 题，已完成 {len(done)} 题，run_id={args.run_id}")
    for i, inst in enumerate(instances, 1):
        iid = inst["instance_id"]
        if iid in done:
            continue
        print(f"\n===== [{i}/{len(instances)}] {iid} =====", flush=True)
        inst_dir = run_dir / "instances" / iid
        inst_dir.mkdir(parents=True, exist_ok=True)

        ws = make_workspace(ensure_repo(inst["repo"]), inst["base_commit"], iid, args.run_id)

        # 只把 Agent 需要的字段写给 worker，答案和判分测试不出现在 worker 进程里
        retrieval = retriever(inst) if retriever else None
        if retrieval is not None:
            (inst_dir / "retrieval.json").write_text(
                json.dumps(retrieval, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"检索命中 {len(retrieval['hits'])} 条："
                  f"{[(h['id'], h['score']) for h in retrieval['hits']]}", flush=True)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"instance_id": iid, "problem_statement": inst["problem_statement"],
                       # 只把 Memory Payload 交给 worker，不带分数和来源题号
                       "memories": [h["payload"] for h in retrieval["hits"]] if retrieval else []}, f)
            instance_file = f.name

        cmd = [sys.executable, str(BENCH_DIR / "agent_worker.py"),
               "--workspace", str(ws), "--instance-file", instance_file,
               "--out-dir", str(inst_dir), "--max-iterations", str(args.max_iterations)]
        # worker 不继承代理变量：代理只给 git clone 用，DeepSeek 直连更稳定
        # （openai SDK 会自动读取 HTTPS_PROXY，代理一抖动就会报 Connection error）
        worker_env = {k: v for k, v in os.environ.items()
                      if k.lower() not in ("https_proxy", "http_proxy", "all_proxy")}
        with (inst_dir / "worker.log").open("w", encoding="utf-8") as log:
            try:
                proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                      timeout=args.timeout, env=worker_env)
                exit_code = proc.returncode
            except subprocess.TimeoutExpired:
                exit_code = "timeout"
        Path(instance_file).unlink(missing_ok=True)

        patch = extract_patch(ws)
        (inst_dir / "patch.diff").write_text(patch, encoding="utf-8")

        stats_file = inst_dir / "stats.json"
        stats = json.loads(stats_file.read_text(encoding="utf-8")) if stats_file.exists() else {
            "instance_id": iid, "finish": "worker_failed"}
        stats.update({"worker_exit": exit_code, "patch_lines": patch.count("\n"),
                      "empty_patch": not patch.strip()})
        if retrieval is not None:
            stats.update({"tau": args.tau, "k": args.k, "query_mode": args.query_mode,
                          "retrieval": args.retrieval,
                          "memory_hits": len(retrieval["hits"]),
                          "memory_ids": [h["id"] for h in retrieval["hits"]],
                          "memory_scores": [h["score"] for h in retrieval["hits"]]})

        # API 报错 / worker 崩溃属于基础设施故障，不是 Agent 能力问题：
        # 不写入结果，下次用同一个 run_id 重跑时会自动补做这道题
        if stats.get("finish") in ("error", "worker_failed"):
            print(f"基础设施故障，跳过不计分（{stats.get('error')}），重跑同一 run_id 可补做", flush=True)
            with (run_dir / "infra_failures.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(stats, ensure_ascii=False) + "\n")
            if not args.keep_workspace:
                shutil.rmtree(ws, ignore_errors=True)
            continue

        with preds_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"instance_id": iid, "model_name_or_path": args.model_name,
                                "model_patch": patch}, ensure_ascii=False) + "\n")
        with stats_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(stats, ensure_ascii=False) + "\n")

        print(f"finish={stats.get('finish')} iters={stats.get('iterations')} "
              f"tools={stats.get('tool_calls')} patch_lines={stats['patch_lines']}", flush=True)
        if not args.keep_workspace:
            shutil.rmtree(ws, ignore_errors=True)

    print(f"\n完成。判分文件：{preds_path}")


if __name__ == "__main__":
    main()
