#!/usr/bin/env python3
"""
用 swebench 官方 harness 在本地 Docker 里给 preds.jsonl 判分。

需要在 swebench-eval 环境里运行（不是 code-agent）：
    conda activate swebench-eval
    python benchmark/evaluate.py --run-id baseline_r1
    # train 这种只判一次、题目多的集合，分批判分并删除用过的镜像，避免超出 Docker 磁盘上限：
    python benchmark/evaluate.py --run-id baseline_train_r1 --batch-size 20

为什么要先手动 pull：
    官方镜像只有 linux/amd64 版本，Apple Silicon 上 harness 默认按 arm64 去拉，会报
    "no matching manifest for linux/arm64"。这里先用 --platform linux/amd64 拉到本地，
    harness 发现本地已有镜像就直接用，Docker Desktop 会通过 Rosetta 模拟运行。

可以安全地重跑：已经有判分结果的题会跳过（不拉镜像、不判分）。

结果：benchmark/eval/<model_name>.<run_id>.json，日志在 benchmark/eval/logs/
"""

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
DOCKER_BIN = "/Applications/Docker.app/Contents/Resources/bin"


def image_name(instance_id: str) -> str:
    # django__django-7530 → swebench/sweb.eval.x86_64.django_1776_django-7530:latest
    return f"swebench/sweb.eval.x86_64.{instance_id.replace('__', '_1776_')}:latest"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, help="benchmark/runs/ 下的目录名")
    parser.add_argument("--max-workers", type=int, default=2, help="同时判分几道题")
    parser.add_argument("--pull-workers", type=int, default=4, help="同时拉取几个镜像")
    parser.add_argument("--batch-size", type=int, default=0,
                        help="分批判分：每批拉取→判分→删除本批镜像。0 表示不分批（镜像保留，适合 val/test）")
    args = parser.parse_args()

    preds = BENCH_DIR / "runs" / args.run_id / "preds.jsonl"
    if not preds.exists():
        sys.exit(f"找不到 {preds}")
    ids = [json.loads(l)["instance_id"] for l in preds.open(encoding="utf-8")]
    model_name = json.loads(preds.open(encoding="utf-8").readline())["model_name_or_path"]
    log_root = BENCH_DIR / "eval" / "logs" / "run_evaluation" / args.run_id / model_name

    env = dict(os.environ)
    env["PATH"] = f"{DOCKER_BIN}:{env['PATH']}"
    # Docker Desktop 的 socket 不在默认的 /var/run/docker.sock
    env.setdefault("DOCKER_HOST", f"unix://{Path.home()}/.docker/run/docker.sock")

    def scored(iid):
        """已经有判分结果的题（harness 写出了 report.json）。重跑时不再拉镜像、不再判分。"""
        return (log_root / iid / "report.json").exists()

    def has_image(img):
        return subprocess.run(["docker", "image", "inspect", img], env=env,
                              capture_output=True).returncode == 0

    def pull(img):
        # 失败后等一段时间再重试（10s、30s、60s、120s），网络短暂中断（比如切换网络）时能自己恢复。
        # 5 次都失败就跳过：这道题判分会报错、没有结果，最后的补判环节会再试一次
        waits = [10, 30, 60, 120]
        for attempt in range(1, len(waits) + 2):
            print(f"pull {img}（第 {attempt} 次）", flush=True)
            try:
                r = subprocess.run(["docker", "pull", "--platform", "linux/amd64", "--quiet", img],
                                   env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=1800)
                if r.returncode == 0:
                    print(f"  done {img}", flush=True)
                    return True
            except subprocess.TimeoutExpired:
                pass
            if attempt <= len(waits):
                time.sleep(waits[attempt - 1])
        print(f"  拉取失败，跳过：{img}", flush=True)
        return False

    out_dir = BENCH_DIR / "eval"
    out_dir.mkdir(exist_ok=True)
    harness = [sys.executable, "-m", "swebench.harness.run_evaluation",
               "-d", "SWE-bench/SWE-bench_Verified", "-p", str(preds),
               "--max_workers", str(args.max_workers), "-id", args.run_id]

    def evaluate_ids(batch):
        batch = [i for i in batch if not scored(i)]
        if not batch:
            print("本批都已判过分，跳过", flush=True)
            return
        # 本地已有的镜像直接复用，只拉缺的；同时拉 --pull-workers 个
        missing = [image_name(i) for i in batch if not has_image(image_name(i))]
        print(f"{len(batch)} 题待判，本地已有 {len(batch) - len(missing)} 个镜像，需要拉取 {len(missing)} 个",
              flush=True)
        with ThreadPoolExecutor(args.pull_workers) as pool:
            ok = sum(pool.map(pull, missing))
        print(f"拉取完成：成功 {ok}，失败 {len(missing) - ok}", flush=True)
        # 只判镜像已经在本地的题；拉取失败的留给补判，免得 harness 用 arm64 去拉又报错
        ready = [i for i in batch if has_image(image_name(i))]
        if ready:
            subprocess.run(harness + ["-i", *ready], env=env, cwd=out_dir, check=True,
                           stdin=subprocess.DEVNULL)

    def remove_images(batch):
        for i in batch:
            subprocess.run(["docker", "rmi", image_name(i)], env=env, capture_output=True)

    if not args.batch_size:
        evaluate_ids(ids)
    else:
        # 分批：只删本批题目的镜像。各镜像共用的底层（系统、依赖环境）还被别的镜像引用，不会被删
        batches = [ids[i:i + args.batch_size] for i in range(0, len(ids), args.batch_size)]
        for n, batch in enumerate(batches, 1):
            print(f"\n===== 第 {n}/{len(batches)} 批 =====", flush=True)
            evaluate_ids(batch)
            remove_images(batch)
            print(f"已删除本批 {len(batch)} 个镜像", flush=True)

    # 补判：前面因为拉取失败等原因没有结果的题，再试一轮
    left = [i for i in ids if not scored(i)]
    if left:
        print(f"\n===== 补判 {len(left)} 题 =====", flush=True)
        evaluate_ids(left)
        if args.batch_size:
            remove_images(left)
    left = [i for i in ids if not scored(i)]
    print(f"\n仍没有判分结果：{len(left)} 题" + (f"：{left}" if left else ""), flush=True)

    # 带 -i 判分时，总报告只含那一批。最后按全部题目的判分日志重新生成总报告（不再跑测试）
    subprocess.run(harness + ["--rewrite_reports", "True"], env=env, cwd=out_dir, check=True,
                   stdin=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
