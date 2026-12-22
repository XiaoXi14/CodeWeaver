"""
查询改写缓存：每道题的 issue 只改写一次，之后所有 (tau, k) 组合都用同一个查询。

改写由 LLM 生成，每次结果略有不同。如果每组参数各自改写一次，组与组之间的差异里
就混进了改写的随机性，网格搜索比较的就不只是 tau 和 k 了。
"""

import json
from pathlib import Path
from typing import Dict

from memory.extract import rewrite_query

CACHE_PATH = Path(__file__).resolve().parent / "query_cache.jsonl"


def load_cache() -> Dict[str, Dict]:
    if not CACHE_PATH.exists():
        return {}
    return {json.loads(l)["instance_id"]: json.loads(l)["query"] for l in CACHE_PATH.open(encoding="utf-8")}


def get_query(llm, model: str, inst: Dict, cache: Dict[str, Dict]) -> Dict:
    iid = inst["instance_id"]
    if iid not in cache:
        cache[iid] = rewrite_query(llm, model, inst["problem_statement"])
        with CACHE_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"instance_id": iid, "query": cache[iid]}, ensure_ascii=False) + "\n")
    return cache[iid]
