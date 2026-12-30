"""Dual-corpus ingestion pipeline: PII-scrubs Tier-2 tickets and supersedes old Tier-1 policies."""

from __future__ import annotations

from ecom_support.dlp import DlpService
from ecom_support.embeddings import EmbeddingClient, get_embedding_client
from ecom_support.models import CorpusTier, KnowledgeChunk, KnowledgeDocumentInput
from ecom_support.storage import ArtifactStore, SupportRepository
from services.ingestion.chunker import chunk_document


class KnowledgeIngestionPipeline:
    """Ingests Tier-1 POLICY_MANUAL and Tier-2 HISTORICAL_TICKET docs safely."""

    def __init__(
        self,
        repo: SupportRepository,
        dlp: DlpService | None = None,
        embedder: EmbeddingClient | None = None,
        artifacts: ArtifactStore | None = None,
    ) -> None:
        self._repo = repo
        self._dlp = dlp or DlpService()
        self._embedder = embedder or get_embedding_client()
        self._artifacts = artifacts or ArtifactStore()

    def ingest_document(self, doc: KnowledgeDocumentInput) -> list[KnowledgeChunk]:
        text_to_index = doc.content
        if doc.corpus_tier == CorpusTier.HISTORICAL_TICKET:
            # INV-06 / FR-02: Scrub PII BEFORE chunking, embedding, or persisting
            redacted = self._dlp.scrub_text(doc.content)
            text_to_index = redacted.scrubbed_text

        self._artifacts.save_bytes(
            f"knowledge/{doc.corpus_tier.value.lower()}/{doc.doc_id}_v{doc.version}.txt",
            text_to_index.encode("utf-8"),
            content_type="text/plain",
        )

        if doc.corpus_tier == CorpusTier.POLICY_MANUAL:
            # FR-03 / INV-07: Immediately deactivate prior versions of this policy
            self._repo.deactivate_prior_policy_versions(doc.doc_id, keep_version=doc.version)

        section_chunks = chunk_document(text_to_index)
        if not section_chunks:
            return []

        texts = [f"{doc.title} | {sec} | {body}" for sec, body in section_chunks]
        vectors = self._embedder.embed_texts(texts)

        chunks = [
            KnowledgeChunk(
                doc_id=doc.doc_id,
                title=doc.title,
                section=sec,
                corpus_tier=doc.corpus_tier,
                country_code=doc.country_code.upper(),
                sku=doc.sku.upper() if doc.sku else None,
                version=doc.version,
                active=True,
                customer_scope_id=doc.customer_scope_id,
                content=body,
                embedding=vec,
            )
            for (sec, body), vec in zip(section_chunks, vectors)
        ]
        self._repo.save_knowledge_chunks(chunks)
        return chunks
