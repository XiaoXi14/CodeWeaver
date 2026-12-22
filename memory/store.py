"""
记忆库：FAISS 向量检索 + 可选的 context 词法重排。

两种检索模式（search 的 mode 参数）：
  dense   召回：problem + context 拼成一句话做向量，余弦相似度
          排序：余弦相似度
  hybrid  召回：只用 problem 做向量，余弦相似度（向量只负责它擅长的语义部分）
          排序：context 的 BM25 分数（标识符字面匹配），同分时按余弦相似度

两种模式下 tau 和 Top-K 的含义相同：先取余弦相似度最高的 K 条，再去掉低于 tau 的。
所以"注入哪些记忆"只由余弦相似度决定，BM25 只决定它们的先后顺序
（相似度最高的放在 prompt 最后，见 agent_worker.format_memories）。

- 向量化：all-MiniLM-L6-v2，向量做 L2 归一化。
- 索引：IndexFlatIP（内积）。向量归一化后，内积 = 余弦相似度。
"""

import json
from pathlib import Path
from typing import Dict, List, Optional

import faiss
import numpy as np
from sentence_transformers import SentenceTransformer

from memory.lexical import BM25, context_tokens

EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
PAYLOAD_FIELDS = ("problem", "solution", "context")
MODES = ("dense", "hybrid")


def retrieval_text(item: Dict) -> str:
    """dense 模式的 Retrieval Text = problem + context。solution 不参与检索。"""
    return item["problem"] + "\nContext: " + "; ".join(item.get("context", []))


def payload(item: Dict) -> Dict:
    """Memory Payload = problem + solution + context，完整返回给 Agent。"""
    return {k: item[k] for k in PAYLOAD_FIELDS}


class MemoryStore:
    def __init__(self, model_name: str = EMBED_MODEL):
        self.model_name = model_name
        self.encoder = SentenceTransformer(model_name)
        self.memories: List[Dict] = []     # 每条：payload 字段 + 元数据（id、来源题目、时间）
        self.index_full = None             # dense 模式：problem + context
        self.index_problem = None          # hybrid 模式：只有 problem
        self.bm25: Optional[BM25] = None   # hybrid 模式：context 词法打分

    def _embed(self, texts: List[str]) -> np.ndarray:
        vecs = self.encoder.encode(texts, normalize_embeddings=True, convert_to_numpy=True)
        return vecs.astype("float32")

    def _make_index(self, texts: List[str]):
        vecs = self._embed(texts)
        index = faiss.IndexFlatIP(vecs.shape[1])
        index.add(vecs)
        return index

    def _build_lexical(self) -> None:
        self.bm25 = BM25([context_tokens(m.get("context", [])) for m in self.memories])

    def build(self, memories: List[Dict]) -> None:
        self.memories = list(memories)
        self.index_full = self._make_index([retrieval_text(m) for m in self.memories])
        self.index_problem = self._make_index([m["problem"] for m in self.memories])
        self._build_lexical()

    def save(self, bank_dir: Path) -> None:
        bank_dir = Path(bank_dir)
        bank_dir.mkdir(parents=True, exist_ok=True)
        with (bank_dir / "memories.jsonl").open("w", encoding="utf-8") as f:
            for m in self.memories:
                f.write(json.dumps(m, ensure_ascii=False) + "\n")
        faiss.write_index(self.index_full, str(bank_dir / "index.faiss"))
        faiss.write_index(self.index_problem, str(bank_dir / "index_problem.faiss"))
        (bank_dir / "meta.json").write_text(json.dumps(
            {"embed_model": self.model_name, "count": len(self.memories)}, indent=2))

    @classmethod
    def load(cls, bank_dir: Path) -> "MemoryStore":
        bank_dir = Path(bank_dir)
        meta = json.loads((bank_dir / "meta.json").read_text())
        store = cls(meta["embed_model"])
        store.memories = [json.loads(l) for l in (bank_dir / "memories.jsonl").open(encoding="utf-8")]
        store.index_full = faiss.read_index(str(bank_dir / "index.faiss"))
        problem_path = bank_dir / "index_problem.faiss"
        if problem_path.exists():
            store.index_problem = faiss.read_index(str(problem_path))
        else:   # 旧版记忆库只有 dense 索引：现场补建，不影响 dense 结果
            store.index_problem = store._make_index([m["problem"] for m in store.memories])
        store._build_lexical()
        return store

    def search(self, query: Dict, tau: float, k: int, mode: str = "dense") -> List[Dict]:
        """query 是改写后的 {"problem", "context"}。

        返回 [{"id", "score", "bm25", "source_instance", "source_created_at", "payload"}]，
        按"最相关在前"排序（dense：余弦；hybrid：BM25，同分看余弦）。
        """
        if mode not in MODES:
            raise ValueError(f"mode 必须是 {MODES} 之一")
        if not self.memories or k <= 0:
            return []
        if mode == "dense":
            index, q_text = self.index_full, retrieval_text(query)
        else:
            index, q_text = self.index_problem, query["problem"]
        scores, idxs = index.search(self._embed([q_text]), min(k, len(self.memories)))  # 约束 1：Top-K
        q_tokens = context_tokens(query.get("context", []))
        hits = []
        for score, i in zip(scores[0], idxs[0]):
            if i < 0 or score < tau:                                                    # 约束 2：余弦 ≥ tau
                continue
            m = self.memories[i]
            hits.append({"id": m["id"], "score": round(float(score), 4),
                         "bm25": round(self.bm25.score(q_tokens, int(i)), 4),
                         "source_instance": m.get("source_instance"),
                         "source_created_at": m.get("source_created_at"),
                         "payload": payload(m)})
        if mode == "hybrid":
            hits.sort(key=lambda h: (h["bm25"], h["score"]), reverse=True)
        return hits
