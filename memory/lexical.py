"""
context 的词法匹配：标识符拆词 + BM25。

为什么要拆词：context 是 LLM 生成的标签，两边写法常常不一致，例如记忆里是 `Query.combine`，
查询里是 `django.db.models.sql.query.Query.combine`。按点号、斜杠、下划线、驼峰拆开后，
两边都会得到 `query`、`combine`，才能匹配上。

为什么用 BM25：`django`、`models` 这类词几乎每条记忆都有，BM25 的 IDF 会把它们降权，
只有少数记忆才有的词（比如 `change_aliases`）才会拉开分数。
"""

import math
import re
from collections import Counter
from typing import Dict, List

# 几乎每条都有、没有区分度的词；BM25 的 IDF 也会降权，这里提前去掉更干净
STOPWORDS = {"django", "py", "the", "a", "an", "of", "and", "or", "in", "to", "for", "with",
             "self", "def", "class", "method", "function", "module", "init"}


def tokenize(text: str) -> List[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)     # 驼峰拆开：QuerySet → Query Set
    words = re.split(r"[^A-Za-z0-9]+", text.lower())          # 点号、斜杠、下划线、括号等都当分隔符
    return [w for w in words if len(w) >= 2 and w not in STOPWORDS]


def context_tokens(context: List[str]) -> List[str]:
    return tokenize(" ".join(context))


class BM25:
    def __init__(self, docs: List[List[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = [len(d) for d in docs]
        self.avg_len = (sum(self.len) / len(docs)) if docs else 0.0
        n = len(docs)
        df = Counter(t for d in docs for t in set(d))
        self.idf: Dict[str, float] = {t: math.log((n - c + 0.5) / (c + 0.5) + 1) for t, c in df.items()}

    def score(self, query: List[str], i: int) -> float:
        tf, dl = self.tf[i], self.len[i]
        s = 0.0
        for t in set(query):
            if t not in tf:
                continue
            f = tf[t]
            s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avg_len or 1)))
        return s
