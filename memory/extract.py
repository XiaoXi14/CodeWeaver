"""
用 LLM 做两件事：
  1. extract_memories：任务结束后，把"issue + Agent 的最终补丁 + 操作过程"归结成 1~2 条记忆。
  2. rewrite_query：检索前，把新 issue 改写成同样的 {problem, context} 格式。

为什么检索前要改写：记忆的检索文本是一句话的 problem 加几个标签，而 issue 原文往往很长
（报错栈、复现代码）。直接拿长 issue 去比短记忆，向量空间里不对称，相似度不可靠；
all-MiniLM-L6-v2 还会把 256 token 之后的内容截断。改写后两边格式一致，比较的是同一种东西。
改写只看 issue，看不到任何答案。
"""

import json
from typing import Dict, List

import httpx2   # 当前 openai SDK 的底层 HTTP 库（旧版本叫 httpx）
import openai

# 两个提示词都要求"可迁移"：记忆要帮到未来的相似问题，不是复述这一题
EXTRACT_PROMPT = """You maintain a memory bank of reusable debugging experience for a coding agent \
that fixes GitHub issues in the Django code base.

Below is a task the agent RESOLVED (its patch passed the hidden tests): the issue, the agent's \
final patch, and the actions it took. Distill 1 or 2 pieces of experience that would help solve \
DIFFERENT BUT SIMILAR future issues.

For each item:
- problem: the general bug pattern or symptom in one sentence. Describe the class of problem, \
not the exact names used in this issue.
- solution: how to fix this kind of problem in 1-3 sentences: where to look (module / class / \
function) and what kind of change to make.
- context: 2-5 short tags, e.g. the Django component, key module paths, key classes or APIs.

Reply with JSON only: {"memories": [{"problem": "...", "solution": "...", "context": ["..."]}]}"""

QUERY_PROMPT = """You help a coding agent search a memory bank of past Django bug fixes.
Memories are indexed by a one-sentence `problem` (the general bug pattern or symptom, not the \
exact names in the issue) and 2-5 `context` tags (Django component, module paths, classes, APIs).

Rewrite the new issue below into the same format so it can be matched against the memory bank. \
Do not guess the fix.

Reply with JSON only: {"problem": "...", "context": ["..."]}"""


def make_client(api_key: str, base_url: str) -> openai.OpenAI:
    # trust_env=False：不读取 HTTPS_PROXY 等环境变量，DeepSeek 直连（走代理时连接不稳定）
    return openai.OpenAI(api_key=api_key, base_url=base_url, max_retries=6, timeout=120,
                         http_client=httpx2.Client(trust_env=False))


def _chat_json(client, model: str, system: str, user: str) -> Dict:
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        response_format={"type": "json_object"},
        extra_body={"thinking": {"type": "disabled"}},   # 归纳类任务不需要思考模式，更快更省
    )
    return json.loads(resp.choices[0].message.content)


def summarize_actions(trajectory: List[Dict], max_items: int = 40) -> str:
    """把轨迹压成一串"工具名(关键参数)"，让 LLM 知道 Agent 看了哪些文件、做了什么。"""
    steps = []
    for msg in trajectory:
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc.get("arguments") or "{}")
            except json.JSONDecodeError:
                args = {}
            key = args.get("file_path") or args.get("pattern") or args.get("command") or args.get("path") or ""
            steps.append(f"{tc.get('name')}({str(key)[:100]})")
    if len(steps) > max_items:
        steps = steps[:max_items // 2] + ["..."] + steps[-max_items // 2:]
    return "\n".join(steps)


def _clean(item: Dict) -> Dict:
    ctx = item.get("context") or []
    if isinstance(ctx, str):
        ctx = [ctx]
    return {"problem": str(item.get("problem", "")).strip(),
            "solution": str(item.get("solution", "")).strip(),
            "context": [str(c).strip() for c in ctx if str(c).strip()][:5]}


def extract_memories(client, model: str, issue: str, patch: str, trajectory: List[Dict]) -> List[Dict]:
    user = (f"<issue>\n{issue[:4000]}\n</issue>\n\n"
            f"<final_patch>\n{patch[:6000]}\n</final_patch>\n\n"
            f"<actions>\n{summarize_actions(trajectory)}\n</actions>")
    data = _chat_json(client, model, EXTRACT_PROMPT, user)
    items = [_clean(m) for m in data.get("memories", [])][:2]
    return [m for m in items if m["problem"] and m["solution"]]


def rewrite_query(client, model: str, issue: str) -> Dict:
    data = _chat_json(client, model, QUERY_PROMPT, f"<issue>\n{issue[:4000]}\n</issue>")
    item = _clean({**data, "solution": "-"})
    return {"problem": item["problem"], "context": item["context"]}
