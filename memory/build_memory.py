#!/usr/bin/env python3
"""
从 train 集的 baseline 运行结果构建记忆库。

只用"已解决"的题目：判分通过说明 Agent 的方案确实正确，记忆里不会混进错误经验。

用法（code-agent 环境）：
    python memory/build_memory.py --run-id baseline_train_r1
    # 判分报告默认读 benchmark/eval/coding-agent-baseline.<run_id>.json
    # 还没判分时可以先用 --all 对全部题目抽取（只用于调试）

输出：memory/bank/<run_id>/{memories.jsonl, index.faiss, meta.json, extract_log.jsonl}
抽取支持断点续跑：extract_log.jsonl 里已有的题目会跳过。
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config import Config                                # noqa: E402
from memory.extract import extract_memories, make_client  # noqa: E402
from memory.store import MemoryStore                     # noqa: E402

DATA = ROOT / "benchmark" / "data" / "django" / "train.jsonl"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, help="train 集的运行 id，例如 baseline_train_r1")
    parser.add_argument("--report", help="判分报告路径")
    parser.add_argument("--all", action="store_true", help="不看判分结果，对全部题目抽取（调试用）")
    parser.add_argument("--extract-model", default="deepseek-flash")
    args = parser.parse_args()

    run_dir = ROOT / "benchmark" / "runs" / args.run_id
    tasks = {json.loads(l)["instance_id"]: json.loads(l) for l in DATA.open(encoding="utf-8")}

    if args.all:
        selected = [i for i in tasks if (run_dir / "instances" / i / "trajectory.json").exists()]
    else:
        report = Path(args.report or ROOT / "benchmark" / "eval" / f"coding-agent-baseline.{args.run_id}.json")
        selected = [i for i in json.loads(report.read_text())["resolved_ids"] if i in tasks]
    selected.sort(key=lambda i: tasks[i]["created_at"])
    print(f"参与抽取的题目：{len(selected)}")

    bank_dir = ROOT / "memory" / "bank" / args.run_id
    bank_dir.mkdir(parents=True, exist_ok=True)
    log_path = bank_dir / "extract_log.jsonl"
    done = {}
    if log_path.exists():
        done = {json.loads(l)["instance_id"]: json.loads(l) for l in log_path.open(encoding="utf-8")}

    resolved = Config.resolve()
    client = make_client(resolved["api_key"], resolved["base_url"])

    for n, iid in enumerate(selected, 1):
        if iid in done:
            continue
        inst_dir = run_dir / "instances" / iid
        trajectory = json.loads((inst_dir / "trajectory.json").read_text(encoding="utf-8"))
        patch = (inst_dir / "patch.diff").read_text(encoding="utf-8")
        try:
            items = extract_memories(client, args.extract_model, tasks[iid]["problem_statement"], patch, trajectory)
            entry = {"instance_id": iid, "memories": items}
        except Exception as e:
            entry = {"instance_id": iid, "memories": [], "error": str(e)}
        with log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        done[iid] = entry
        print(f"[{n}/{len(selected)}] {iid}: {len(entry['memories'])} 条 {entry.get('error', '')}", flush=True)

    memories = []
    for iid in selected:
        for j, m in enumerate(done.get(iid, {}).get("memories", [])):
            memories.append({"id": f"{iid}#{j}", "source_instance": iid,
                             "source_created_at": tasks[iid]["created_at"], **m})
    store = MemoryStore()
    store.build(memories)
    store.save(bank_dir)
    print(f"记忆库已保存：{bank_dir}，共 {len(memories)} 条")


if __name__ == "__main__":
    main()
