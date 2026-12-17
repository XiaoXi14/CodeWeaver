#!/usr/bin/env python3
"""
下载 SWE-bench 数据集到 benchmark/data/，并按仓库统计题目分布。

用法：
    python benchmark/load_swebench.py                 # 默认 Verified（500 题）
    python benchmark/load_swebench.py --subset lite   # Lite（300 题）

国内直连 HuggingFace 会超时，可只对本次命令走代理：
    HTTPS_PROXY=http://127.0.0.1:3213 python benchmark/load_swebench.py

输出：
    benchmark/data/swebench_<subset>.jsonl   每行一道题，已按 (repo, created_at) 排序
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from datasets import load_dataset

SUBSETS = {
    "verified": "princeton-nlp/SWE-bench_Verified",
    "lite": "princeton-nlp/SWE-bench_Lite",
}

# 跑 Agent 只需要这些字段。
# 注意：patch（官方答案）和 test_patch（判分用的测试）绝对不能给 Agent 看，
# 这里保存下来只是为了本地分析；runner 只会把 problem_statement 交给 Agent。
FIELDS = [
    "instance_id", "repo", "base_commit", "created_at", "version",
    "problem_statement", "hints_text",
    "FAIL_TO_PASS", "PASS_TO_PASS", "patch", "test_patch",
]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--subset", choices=SUBSETS, default="verified")
    args = parser.parse_args()

    ds = load_dataset(SUBSETS[args.subset], split="test")
    rows = [{k: r[k] for k in FIELDS if k in r} for r in ds]
    # 按仓库、再按 issue 创建时间排序：做经验复用实验时，
    # 同一仓库的题目要按时间先后依次做，记忆只能来自"更早"的题目，避免穿越。
    rows.sort(key=lambda r: (r["repo"], r["created_at"]))

    out_dir = Path(__file__).parent / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"swebench_{args.subset}.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"已保存 {len(rows)} 题 → {out}")
    print("\n各仓库题目数：")
    for repo, n in Counter(r["repo"] for r in rows).most_common():
        print(f"  {repo:<35} {n}")


if __name__ == "__main__":
    main()
