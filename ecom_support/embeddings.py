"""EU-regional Vertex AI Embeddings and deterministic offline mock embeddings (INV-01)."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

from ecom_support import config

_WORD_RE = re.compile(r"[a-z0-9]{2,}")


class EmbeddingClient(Protocol):
    def embed_texts(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class DeterministicMockEmbeddingClient:
    """Zero-cost 64-dim normalized bag-of-words + character-trigram hash embedder for offline RAG."""

    DIM = 64

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.DIM
        lowered = text.lower()
        tokens = _WORD_RE.findall(lowered)
        # Weight whole words higher than character trigrams so semantic + SKU tokens align cleanly
        features: list[tuple[str, float]] = [(f"w:{tok}", 2.0) for tok in tokens]
        for tok in tokens:
            if len(tok) >= 3:
                for i in range(len(tok) - 2):
                    features.append((f"tri:{tok[i:i+3]}", 0.5))

        for feat, weight in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=4).digest()
            idx = int.from_bytes(digest, "little") % self.DIM
            sign = 1.0 if (digest[0] & 1) == 0 else -1.0
            vec[idx] += sign * weight

        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return vec
        return [round(v / norm, 6) for v in vec]

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed_one(text)


class VertexEmbeddingClient:
    """EU-regional Vertex AI text embedding client (enforces INV-01)."""

    def __init__(self, project_id: str | None = None, location: str | None = None) -> None:
        target_loc = (location or config.EMBEDDING_LOCATION).strip().lower()
        config.check_eu_residency(embedding_location=target_loc, project_id=project_id)
        from google import genai  # lazy import

        self.project_id = project_id or config.PROJECT_ID
        self.location = target_loc
        self.client = genai.Client(vertexai=True, project=self.project_id, location=self.location)

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        resp = self.client.models.embed_content(
            model=config.EMBEDDING_MODEL_NAME,
            contents=texts,
        )
        return [list(emb.values) for emb in resp.embeddings]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([text])[0]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def get_embedding_client() -> EmbeddingClient:
    if config.USE_MOCK_LLM:
        return DeterministicMockEmbeddingClient()
    config.check_eu_residency()
    return VertexEmbeddingClient()
