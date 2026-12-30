"""Dual-corpus Hybrid Retriever (Lexical + Vector cosine via Reciprocal Rank Fusion + ACLs)."""

from __future__ import annotations

import math
import re
from collections import Counter

from ecom_support import config
from ecom_support.embeddings import EmbeddingClient, cosine_similarity, get_embedding_client
from ecom_support.models import CorpusTier, KnowledgeChunk
from ecom_support.storage import SupportRepository

_TOKEN_RE = re.compile(r"[a-z0-9_-]{2,}")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _bm25_like_score(query_tokens: list[str], doc_text: str) -> float:
    if not query_tokens:
        return 0.0
    doc_tokens = _tokenize(doc_text)
    if not doc_tokens:
        return 0.0
    counts = Counter(doc_tokens)
    doc_len = len(doc_tokens)
    score = 0.0
    for q in set(query_tokens):
        tf = counts.get(q, 0)
        if tf > 0:
            # Saturated TF with gentle length normalization + exact alphanumeric code bonus
            code_bonus = 1.6 if any(ch.isdigit() for ch in q) else 1.0
            score += code_bonus * ((tf * 2.2) / (tf + 1.2 * (0.5 + 0.5 * (doc_len / 80.0))))
    return score


class HybridRetriever:
    """Combines lexical BM25-like scoring + semantic embeddings via RRF with Tier-1 precedence (INV-07)."""

    RRF_K = 60.0
    TIER1_MULTIPLIER = 1.5

    def __init__(
        self,
        repo: SupportRepository,
        embedder: EmbeddingClient | None = None,
    ) -> None:
        self._repo = repo
        self._embedder = embedder or get_embedding_client()

    def search(
        self,
        *,
        query: str,
        country_code: str,
        customer_id: str | None = None,
        sku: str | None = None,
        top_k: int | None = None,
    ) -> list[KnowledgeChunk]:
        k = top_k or config.RETRIEVAL_TOP_K
        q_vec = self._embedder.embed_query(query)
        if getattr(self._repo, "is_postgres", False) and len(q_vec) == 768:
            return self._repo.hybrid_search_postgres(
                query=query,
                query_vec=q_vec,
                country_code=country_code,
                customer_id=customer_id,
                sku=sku,
                top_k=k,
            )

        candidates = self._repo.query_active_chunks(country_code=country_code, customer_id=customer_id)
        if not candidates:
            return []

        q_tokens = _tokenize(query)
        sku_norm = sku.strip().upper() if sku else None

        lex_scored: list[tuple[int, float]] = []
        vec_scored: list[tuple[int, float]] = []

        for idx, chunk in enumerate(candidates):
            searchable = f"{chunk.title} {chunk.section} {chunk.sku or ''} {chunk.content}"
            lex = _bm25_like_score(q_tokens, searchable)
            if sku_norm and chunk.sku and chunk.sku.upper() == sku_norm:
                lex += 2.5
            vec = cosine_similarity(q_vec, chunk.embedding)
            lex_scored.append((idx, lex))
            vec_scored.append((idx, vec))

        lex_ranked = [idx for idx, _ in sorted(lex_scored, key=lambda x: x[1], reverse=True)]
        vec_ranked = [idx for idx, _ in sorted(vec_scored, key=lambda x: x[1], reverse=True)]

        lex_rank_map = {idx: rank + 1 for rank, idx in enumerate(lex_ranked)}
        vec_rank_map = {idx: rank + 1 for rank, idx in enumerate(vec_ranked)}
        lex_val_map = dict(lex_scored)
        vec_val_map = dict(vec_scored)

        fused: list[KnowledgeChunk] = []
        for idx, chunk in enumerate(candidates):
            lex_val = lex_val_map[idx]
            vec_val = vec_val_map[idx]
            # Filter out completely unrelated chunks when neither lexical nor vector matches meaningfully
            if lex_val <= 0.0 and vec_val < 0.25:
                continue
            rrf = (1.0 / (self.RRF_K + lex_rank_map[idx])) + (1.0 / (self.RRF_K + vec_rank_map[idx]))
            # Tier-1 authoritative policies outrank Tier-2 historical tickets (INV-07)
            if chunk.corpus_tier == CorpusTier.POLICY_MANUAL:
                rrf *= self.TIER1_MULTIPLIER
            # Extra boost for explicit lexical hits on exact SKUs / error codes
            rrf += 0.005 * min(lex_val, 5.0)
            scored_chunk = chunk.model_copy(update={"score": round(rrf, 6)})
            fused.append(scored_chunk)

        fused.sort(key=lambda c: c.score, reverse=True)
        return fused[:k]
