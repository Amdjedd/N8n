"""Embeddings : Ollama (nomic-embed-text) avec repli lexical déterministe.

Le repli "hashing" (feature hashing sur unigrammes/bigrammes normalisés)
est gratuit, hors-ligne et suffisant pour retrouver des souvenirs proches
lexicalement. Le nom du modèle est stocké avec chaque vecteur : la
recherche ne compare que des vecteurs issus du même modèle.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re
import unicodedata
from typing import Protocol

log = logging.getLogger("aiorg.embeddings")


class Embedder(Protocol):
    model_name: str
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _tokens(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    words = re.findall(r"[a-z0-9]{2,}", text)
    return words + [f"{a}_{b}" for a, b in zip(words, words[1:])]


class HashingEmbedder:
    def __init__(self, dim: int = 768):
        self.dim = dim
        self.model_name = f"hashing-{dim}"

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for tok in _tokens(text):
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=8).digest(), "big")
            idx = h % self.dim
            vec[idx] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]


class OllamaEmbedder:
    def __init__(self, provider, model: str, dim: int = 768, fallback: Embedder | None = None):
        self.provider = provider
        self.model = model
        self.dim = dim
        self.fallback = fallback or HashingEmbedder(dim)
        self._ok: bool | None = None

    @property
    def model_name(self) -> str:
        return f"ollama:{self.model}" if self._usable() else self.fallback.model_name

    def _usable(self) -> bool:
        if self._ok is None:
            try:
                self._ok = self.provider.has_model(self.model)
            except Exception:  # noqa: BLE001
                self._ok = False
            if not self._ok:
                log.info("modèle d'embedding %s absent : repli %s", self.model, self.fallback.model_name)
        return bool(self._ok)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if self._usable():
            try:
                vecs = self.provider.embed(self.model, texts)
                if vecs and len(vecs[0]) == self.dim:
                    return vecs
                log.warning("dimension d'embedding inattendue, repli lexical")
            except Exception as exc:  # noqa: BLE001
                log.warning("embedding ollama en échec (%s), repli lexical", exc)
            self._ok = False
        return self.fallback.embed(texts)


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)
