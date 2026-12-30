"""CitationVerifier ensuring every cited policy/manual quote matches an active retrieved chunk (INV-07)."""

from __future__ import annotations

from ecom_support.models import Citation, KnowledgeChunk


class CitationVerifier:
    """Prevents hallucinated policy rules by verifying every citation against retrieved chunks."""

    def verify_citations(
        self,
        citations: list[Citation],
        retrieved_chunks: list[KnowledgeChunk],
    ) -> list[Citation]:
        chunk_by_doc: dict[str, list[KnowledgeChunk]] = {}
        for ch in retrieved_chunks:
            if ch.active:
                chunk_by_doc.setdefault(ch.doc_id, []).append(ch)

        verified_list: list[Citation] = []
        for cit in citations:
            matching_chunks = chunk_by_doc.get(cit.doc_id, [])
            quote_norm = " ".join(cit.quote.strip().lower().split())
            is_valid = False
            if quote_norm and matching_chunks:
                for ch in matching_chunks:
                    content_norm = " ".join(ch.content.lower().split())
                    if quote_norm in content_norm:
                        is_valid = True
                        break
            verified_list.append(cit.model_copy(update={"verified": is_valid}))
        return verified_list
