#!/usr/bin/env python3
"""
用 swebench 官方 harness 在本地 Docker 里给 preds.jsonl 判分。

需要在 swebench-eval 环境里运行（不是 code-agent）：
    conda activate swebench-eval
    python benchmark/evaluate.py --run-id baseline_r1

为什么要先手动 pull：
    官方镜像只有 linux/amd64 版本，Apple Silicon 上 harness 默认按 arm64 去拉，会报
    "no matching manifest for linux/arm64"。这里先用 --platform linux/amd64 拉到本地，
    harness 发现本地已有镜像就直接用，Docker Desktop 会通过 Rosetta 模拟运行。

结果：benchmark/eval/<model_name>.<run_id>.json，日志在 benchmark/eval/logs/
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
DOCKER_BIN = "/Applications/Docker.app/Contents/Resources/bin"


def image_name(instance_id: str) -> str:
    # django__django-7530 → swebench/sweb.eval.x86_64.django_1776_django-7530:latest
    return f"swebench/sweb.eval.x86_64.{instance_id.replace('__', '_1776_')}:latest"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True, help="benchmark/runs/ 下的目录名")
    parser.add_argument("--max-workers", type=int, default=2)
    args = parser.parse_args()

    preds = BENCH_DIR / "runs" / args.run_id / "preds.jsonl"
    if not preds.exists():
        sys.exit(f"找不到 {preds}")
    ids = [json.loads(l)["instance_id"] for l in preds.open(encoding="utf-8")]

    env = dict(os.environ)
    env["PATH"] = f"{DOCKER_BIN}:{env['PATH']}"
    # Docker Desktop 的 socket 不在默认的 /var/run/docker.sock
    env.setdefault("DOCKER_HOST", f"unix://{Path.home()}/.docker/run/docker.sock")

    for iid in ids:
        img = image_name(iid)
        exists = subprocess.run(["docker", "image", "inspect", img], env=env,
                                capture_output=True).returncode == 0
        if not exists:
            # 拉镜像偶尔超时：重试 3 次，仍失败就跳过，harness 会把这道题记为 error
            for attempt in range(1, 4):
                print(f"pull {img}（第 {attempt} 次）", flush=True)
                if subprocess.run(["docker", "pull", "--platform", "linux/amd64", "--quiet", img],
                                  env=env).returncode == 0:
                    break
            else:
                print(f"  拉取失败，跳过：{img}", flush=True)

    out_dir = BENCH_DIR / "eval"
    out_dir.mkdir(exist_ok=True)
    subprocess.run([sys.executable, "-m", "swebench.harness.run_evaluation",
                    "-d", "SWE-bench/SWE-bench_Verified", "-p", str(preds),
                    "--max_workers", str(args.max_workers), "-id", args.run_id],
                   env=env, cwd=out_dir, check=True)


if __name__ == "__main__":
    main()
