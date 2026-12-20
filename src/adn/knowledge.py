"""专家知识库：Markdown 文档按二级标题切段，BM25 检索。

检索用“中文字符二元组 + 英文/数字词”的混合切词，不依赖任何外部模型，离线可用。
后续如果需要语义检索，可以在 KnowledgeBase.search 里叠加向量召回（例如私有化部署的 bge-m3），接口不变。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

KB_DIR = Path(__file__).parent / "kb"
_WORD = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+")


def tokenize(text: str) -> list[str]:
    out = []
    for tok in _WORD.findall(text.lower()):
        if "\u4e00" <= tok[0] <= "\u9fff":
            out += [tok[i:i + 2] for i in range(len(tok) - 1)] or [tok]
        else:
            out.append(tok)
    return out


@dataclass
class Chunk:
    source: str
    title: str
    text: str
    score: float = 0.0


class KnowledgeBase:
    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self._tf = [Counter(tokenize(c.title + " " + c.title + " " + c.text)) for c in chunks]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = sum(self._len) / max(1, len(self._len))
        df = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    @classmethod
    def from_dir(cls, path: Path) -> "KnowledgeBase":
        chunks = []
        for f in sorted(Path(path).glob("*.md")):
            title, buf = None, []
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.startswith("## "):
                    if title and buf:
                        chunks.append(Chunk(f.name, title, "\n".join(buf).strip()))
                    title, buf = line[3:].strip(), []
                elif title is not None:
                    buf.append(line)
            if title and buf:
                chunks.append(Chunk(f.name, title, "\n".join(buf).strip()))
        return cls(chunks)

    @classmethod
    @lru_cache(maxsize=1)
    def default(cls) -> "KnowledgeBase":
        return cls.from_dir(KB_DIR)

    def search(self, query: str, top_k: int = 4, k1: float = 1.5, b: float = 0.75) -> list[Chunk]:
        q = tokenize(query)
        scored = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if f:
                    s += self._idf[t] * f * (k1 + 1) / (f + k1 * (1 - b + b * self._len[i] / self._avg))
            if s > 0:
                c = self.chunks[i]
                scored.append(Chunk(c.source, c.title, c.text, s))
        scored.sort(key=lambda c: -c.score)
        return scored[:top_k]
