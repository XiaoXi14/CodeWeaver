#!/usr/bin/env python3
"""
在一个独立进程里，让 CodingAgent 处理一道 SWE-bench 题目。

由 run_baseline.py 以子进程方式调用，每道题一个新进程：
对话历史、SystemState、持久化 Shell 都随进程结束而消失，保证题与题之间没有任何记忆。

输出（写到 --out-dir）：
    trajectory.json   完整对话历史（self.messages），以后抽取记忆的原始素材
    stats.json        轮数、工具调用次数、token 用量、结束原因
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

# 评测时禁用联网工具，防止 Agent 去 GitHub 直接找到官方修复
DISABLED_TOOLS = {"WebFetch", "WebSearch"}

PROMPT_TEMPLATE = """You are working in a Python repository located at the current working directory.
Resolve the GitHub issue below by editing the repository's source code.

Rules:
- Make the minimal source code change that fixes the issue.
- Do not modify or delete existing tests.
- You have no internet access. The project's dependencies may not be installed;
  if running code or tests fails for environment reasons, rely on reading the code.
- When you are done, reply with a short summary of the change and stop calling tools.

<issue>
{problem_statement}
</issue>
"""


def format_memories(memories):
    """memories 按相似度从高到低传入。这里倒序排列：相似度最高的一条放在最后，
    紧挨着 prompt 结尾，模型对离结尾越近的内容关注越多。"""
    lines = ["<relevant_experience>",
             "Notes distilled from previously resolved issues in this repository, ordered from "
             "least to most similar to this issue (the last note is the most similar). They may or "
             "may not apply; verify against the actual code before relying on them."]
    for n, m in enumerate(reversed(memories), 1):
        lines += [f"{n}. Problem: {m['problem']}",
                  f"   Solution: {m['solution']}",
                  f"   Context: {', '.join(m['context'])}"]
    lines.append("</relevant_experience>")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--instance-file", required=True)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--max-iterations", type=int, default=50)
    args = parser.parse_args()

    instance = json.loads(Path(args.instance_file).read_text(encoding="utf-8"))
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 必须先切换目录再 import / 创建 Agent：
    # SystemState、Bash 工具、system prompt 里的 git 信息都取自当前目录
    os.chdir(args.workspace)

    from config import Config
    from agent import CodingAgent

    resolved = Config.resolve()
    agent = CodingAgent(
        api_key=resolved["api_key"],
        model=resolved["model"],
        base_url=resolved["base_url"],
        provider=resolved["provider"],
    )

    # 禁用联网工具：模型看不到声明，注册表里也删掉，双保险
    agent.tools = [t for t in agent.tools if t["name"] not in DISABLED_TOOLS]
    for name in DISABLED_TOOLS:
        agent.tool_registry._tools.pop(name, None)

    # 网络抖动时多重试几次（SDK 默认只重试 2 次），单次请求最长 5 分钟
    agent.client = agent.client.with_options(max_retries=6, timeout=300)

    # 包一层 create()，让流式返回的最后一块带上 token 用量
    usage_log = []
    original_create = agent.client.chat.completions.create

    def create_with_usage(**params):
        params["stream_options"] = {"include_usage": True}
        stream = original_create(**params)

        def gen():
            for chunk in stream:
                if getattr(chunk, "usage", None):
                    usage_log.append(chunk.usage.model_dump())
                yield chunk
        return gen()

    agent.client.chat.completions.create = create_with_usage

    stats = {
        "instance_id": instance["instance_id"],
        "model": resolved["model"],
        "thinking": os.getenv("DEEPSEEK_THINKING", "enabled"),
        "max_iterations": args.max_iterations,
        "iterations": 0,
        "tool_calls": 0,
        "finish": "unknown",     # done / max_iterations / error
        "error": None,
    }
    start = time.time()
    prompt = PROMPT_TEMPLATE.format(problem_statement=instance["problem_statement"])
    # 记忆注入：放在第一条 user 消息里，而不是 system prompt。
    # system prompt 在所有题目间保持不变，跨题仍能命中前缀缓存；
    # 记忆只在本题开头出现一次，整题内也是稳定前缀。
    memories = instance.get("memories") or []
    if memories:
        prompt += "\n" + format_memories(memories)
    stats["memory_count"] = len(memories)

    for event in agent.run(prompt, max_iterations=args.max_iterations):
        etype = event["type"]
        if etype == "iteration_start":
            stats["iterations"] = event["iteration"]
            print(f"[iter {event['iteration']}]", flush=True)
        elif etype == "tool_call":
            stats["tool_calls"] += 1
            print(f"  tool: {event['tool']}", flush=True)
        elif etype == "done":
            stats["finish"] = "done"
        elif etype == "max_iterations_reached":
            stats["finish"] = "max_iterations"
        elif etype == "error":
            stats["finish"] = "error"
            stats["error"] = event["error"]
            print(f"  error: {event['error']}", flush=True)

    stats["seconds"] = round(time.time() - start, 1)
    stats["prompt_tokens"] = sum(u.get("prompt_tokens") or 0 for u in usage_log)
    stats["completion_tokens"] = sum(u.get("completion_tokens") or 0 for u in usage_log)
    stats["cache_hit_tokens"] = sum(u.get("prompt_cache_hit_tokens") or 0 for u in usage_log)
    stats["cache_miss_tokens"] = sum(u.get("prompt_cache_miss_tokens") or 0 for u in usage_log)

    (out_dir / "trajectory.json").write_text(
        json.dumps(agent.messages, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "stats.json").write_text(
        json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
