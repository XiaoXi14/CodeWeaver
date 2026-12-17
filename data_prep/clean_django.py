#!/usr/bin/env python3
"""
SWE-bench Verified · django 子集：数据清洗 + 按时间 7:1:2 切分。

为什么按时间切分（而不是随机）：
    记忆库只能由"过去"的任务构建。如果随机切分，train 里会混进比 test 更晚的 issue，
    记忆里可能包含 test 题目之后才出现的修复，相当于"穿越"。所以按 created_at 排序后：
    最早 70% → train（构建记忆库），中间 10% → val（调 tau、k），最晚 20% → test（最终评测）。

清洗规则（命中即剔除，原因写进报告）：
    missing_field   关键字段为空：problem_statement / base_commit / patch / FAIL_TO_PASS
    duplicate_id    instance_id 重复
    answer_leak     issue 正文里已经写出了官方修复（官方补丁新增的代码行大部分出现在 issue 里）
    near_duplicate  与更早的某道题 issue 文本高度相似（Jaccard ≥ 0.8），保留更早的那道
    gold_edits_test 官方补丁修改了测试文件（这类题判分逻辑不干净）

用法（code-agent 环境）：
    HTTPS_PROXY=http://127.0.0.1:3213 python data_prep/clean_django.py

输出：
    data_prep/splits/{train,val,test}_ids.txt   题目 ID 列表（提交到 git，保证可复现）
    data_prep/splits/report.json                清洗与切分统计
    benchmark/data/django/{train,val,test}.jsonl 完整题目数据（不提交，可随时重新生成）
"""

import json
import re
from collections import Counter
from pathlib import Path

from datasets import load_dataset

ROOT = Path(__file__).resolve().parent.parent
SPLIT_DIR = Path(__file__).resolve().parent / "splits"
DATA_DIR = ROOT / "benchmark" / "data" / "django"

RATIOS = {"train": 0.7, "val": 0.1, "test": 0.2}
LEAK_RATIO = 0.5          # 官方补丁里 ≥50% 的有效新增行出现在 issue 中，判定为泄题
DUP_JACCARD = 0.8


def added_lines(patch: str):
    """官方补丁新增的有效代码行（去掉空行、注释、很短的行）。"""
    lines = []
    for line in patch.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            code = line[1:].strip()
            if len(code) >= 20 and not code.startswith("#"):
                lines.append(code)
    return lines


def edited_files(patch: str):
    return re.findall(r"^diff --git a/(\S+) b/", patch, flags=re.M)


def tokens(text: str):
    return set(re.findall(r"\w+", text.lower()))


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def main():
    ds = load_dataset("princeton-nlp/SWE-bench_Verified", split="test")
    rows = [dict(r) for r in ds if r["repo"] == "django/django"]
    rows.sort(key=lambda r: r["created_at"])
    raw_count = len(rows)

    kept, dropped, seen_ids, kept_tokens = [], [], set(), []
    for r in rows:
        reason = None
        f2p = json.loads(r["FAIL_TO_PASS"] or "[]")
        if not (r["problem_statement"].strip() and r["base_commit"] and r["patch"].strip() and f2p):
            reason = "missing_field"
        elif r["instance_id"] in seen_ids:
            reason = "duplicate_id"
        elif any("/tests/" in f or f.startswith("tests/") for f in edited_files(r["patch"])):
            reason = "gold_edits_test"
        else:
            adds = added_lines(r["patch"])
            if adds and sum(a in r["problem_statement"] for a in adds) / len(adds) >= LEAK_RATIO:
                reason = "answer_leak"
            else:
                toks = tokens(r["problem_statement"])
                if any(jaccard(toks, t) >= DUP_JACCARD for t in kept_tokens):
                    reason = "near_duplicate"
        seen_ids.add(r["instance_id"])
        if reason:
            dropped.append({"instance_id": r["instance_id"], "reason": reason})
            continue
        kept.append(r)
        kept_tokens.append(tokens(r["problem_statement"]))

    # 按时间顺序切分：先算 val、test 的题数，剩下的给 train
    n = len(kept)
    n_val, n_test = round(n * RATIOS["val"]), round(n * RATIOS["test"])
    n_train = n - n_val - n_test
    splits = {
        "train": kept[:n_train],
        "val": kept[n_train:n_train + n_val],
        "test": kept[n_train + n_val:],
    }

    # 统计：test / val 中有多少题改动的文件曾在 train 里被改过——衡量"经验可复用"的空间
    train_files = {f for r in splits["train"] for f in edited_files(r["patch"])}

    def overlap(split):
        hit = [r for r in splits[split] if set(edited_files(r["patch"])) & train_files]
        return {"count": len(hit), "ratio": round(len(hit) / max(len(splits[split]), 1), 3)}

    report = {
        "source": "princeton-nlp/SWE-bench_Verified (test split), repo=django/django",
        "raw": raw_count,
        "kept": n,
        "dropped": dict(Counter(d["reason"] for d in dropped)),
        "dropped_ids": dropped,
        "splits": {},
    }
    SPLIT_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for name, items in splits.items():
        (SPLIT_DIR / f"{name}_ids.txt").write_text(
            "\n".join(r["instance_id"] for r in items) + "\n", encoding="utf-8")
        with (DATA_DIR / f"{name}.jsonl").open("w", encoding="utf-8") as f:
            for r in items:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        report["splits"][name] = {
            "count": len(items),
            "date_range": [items[0]["created_at"][:10], items[-1]["created_at"][:10]],
            "difficulty": dict(Counter(r["difficulty"] for r in items)),
            "version": dict(sorted(Counter(r["version"] for r in items).items())),
        }
    report["splits"]["val"]["files_seen_in_train"] = overlap("val")
    report["splits"]["test"]["files_seen_in_train"] = overlap("test")

    (SPLIT_DIR / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"原始 {raw_count} 题 → 保留 {n} 题，剔除 {len(dropped)} 题 {report['dropped']}")
    for d in dropped:
        print(f"  剔除 {d['instance_id']:<28} {d['reason']}")
    for name, s in report["splits"].items():
        print(f"\n[{name}] {s['count']} 题  {s['date_range'][0]} ~ {s['date_range'][1]}")
        print(f"  难度: {s['difficulty']}")
        print(f"  版本: {s['version']}")
        if "files_seen_in_train" in s:
            print(f"  改动文件在 train 中出现过: {s['files_seen_in_train']}")


if __name__ == "__main__":
    main()
