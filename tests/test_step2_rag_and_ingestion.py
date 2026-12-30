"""Step 2 unit tests: Storage, Idempotency DB uniqueness, Dual-Corpus Ingestion, Hybrid RAG, & CitationVerifier."""

from __future__ import annotations

import tempfile

from ecom_support.models import (
    ActionProposal,
    ActionType,
    AuditEvent,
    Citation,
    CorpusTier,
    KnowledgeDocumentInput,
)
from ecom_support.storage import ArtifactStore, SupportRepository, hash_identifier
from services.ingestion.pipeline import KnowledgeIngestionPipeline
from services.ingestion.seed_data import seed_demo_environment
from services.support_agent.citation_verifier import CitationVerifier
from services.support_agent.retriever import HybridRetriever


def test_ingestion_scrubs_ticket_pii_and_supersedes_policy_versions() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = SupportRepository(database_url=f"sqlite:///{tmp}/step2.db")
        try:
            artifacts = ArtifactStore(bucket_name="", local_dir=f"{tmp}/artifacts")
            pipeline = KnowledgeIngestionPipeline(repo=repo, artifacts=artifacts)
            seed_demo_environment(repo, pipeline)

            # Verify seeded ticket has zero raw PII (EVAL-06)
            chunks_de = repo.query_active_chunks(country_code="DE")
            ticket_chunks = [c for c in chunks_de if c.doc_id == "TKT-HIST-771"]
            assert len(ticket_chunks) == 1
            assert "lukas.schmidt@example.de" not in ticket_chunks[0].content
            assert "DE89370400440532013000" not in ticket_chunks[0].content
            assert "[EMAIL]" in ticket_chunks[0].content
            assert "[IBAN]" in ticket_chunks[0].content

            # Ingest Policy v2 (14-day window) and verify v1 is immediately deactivated (FR-03 / EVAL-07)
            pipeline.ingest_document(
                KnowledgeDocumentInput(
                    doc_id="POL-RET-EU-001",
                    title="EU Consumer Return & Refund Policy",
                    corpus_tier=CorpusTier.POLICY_MANUAL,
                    country_code="EU",
                    version=2,
                    content="## Standard Return Window\nUpdated rule: returns accepted within 14 calendar days of delivery.",
                )
            )
            active_pol = [c for c in repo.query_active_chunks(country_code="DE") if c.doc_id == "POL-RET-EU-001"]
            assert len(active_pol) == 1
            assert active_pol[0].version == 2
            assert "14 calendar days" in active_pol[0].content
        finally:
            repo.close()


def test_hybrid_retriever_sku_exact_match_tier1_precedence_and_acls() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        repo = SupportRepository(database_url=f"sqlite:///{tmp}/rag.db")
        try:
            artifacts = ArtifactStore(bucket_name="", local_dir=f"{tmp}/artifacts")
            pipeline = KnowledgeIngestionPipeline(repo=repo, artifacts=artifacts)
            seed_demo_environment(repo, pipeline)

            # Conflicting historical ticket claiming 60-day returns (should lose to Tier-1 Policy)
            pipeline.ingest_document(
                KnowledgeDocumentInput(
                    doc_id="TKT-OLD-999",
                    title="Old Return Exception Ticket",
                    corpus_tier=CorpusTier.HISTORICAL_TICKET,
                    country_code="DE",
                    version=1,
                    content="Return window exception: agent granted 60 calendar days return window for VIP.",
                )
            )
            # Private ticket scoped ONLY to cust-fr-202
            pipeline.ingest_document(
                KnowledgeDocumentInput(
                    doc_id="TKT-PRIV-FR",
                    title="Private French Customer Ticket",
                    corpus_tier=CorpusTier.HISTORICAL_TICKET,
                    country_code="FR",
                    customer_scope_id="cust-fr-202",
                    version=1,
                    content="Private resolution note for FR order delivery.",
                )
            )

            retriever = HybridRetriever(repo=repo)

            # 1. Exact error code E42 + SKU lookup
            manual_hits = retriever.search(
                query="My blender shows Error E42 and burnt smell SKU-BLEND-900",
                country_code="DE",
                customer_id="cust-de-101",
                sku="SKU-BLEND-900",
            )
            assert manual_hits and manual_hits[0].doc_id == "MAN-BLEND-900"

            # 2. Tier-1 policy outranks conflicting Tier-2 ticket (INV-07)
            pol_hits = retriever.search(
                query="What is the standard return window in calendar days?",
                country_code="DE",
                customer_id="cust-de-101",
            )
            assert pol_hits and pol_hits[0].corpus_tier == CorpusTier.POLICY_MANUAL
            assert pol_hits[0].doc_id == "POL-RET-EU-001"

            # 3. Customer A in DE cannot retrieve Customer B's private FR ticket
            de_hits = retriever.search(
                query="Private resolution note for FR order delivery",
                country_code="FR",
                customer_id="cust-de-101",
            )
            assert all(c.doc_id != "TKT-PRIV-FR" for c in de_hits)

            fr_hits = retriever.search(
                query="Private resolution note for FR order delivery",
                country_code="FR",
                customer_id="cust-fr-202",
            )
            assert any(c.doc_id == "TKT-PRIV-FR" for c in fr_hits)
        finally:
            repo.close()


def test_citation_verifier_and_idempotency_and_gdpr_erasure() -> None:
    from datetime import datetime, timedelta, timezone

    with tempfile.TemporaryDirectory() as tmp:
        repo = SupportRepository(database_url=f"sqlite:///{tmp}/verify.db")
        try:
            artifacts = ArtifactStore(bucket_name="", local_dir=f"{tmp}/artifacts")
            pipeline = KnowledgeIngestionPipeline(repo=repo, artifacts=artifacts)
            seed_demo_environment(repo, pipeline)
            retriever = HybridRetriever(repo=repo)

            chunks = retriever.search(query="return window 30 calendar days", country_code="DE")
            verifier = CitationVerifier()
            checked = verifier.verify_citations(
                [
                    Citation(
                        doc_id="POL-RET-EU-001",
                        title="EU Consumer Return & Refund Policy",
                        section="Standard Return Window",
                        quote="within 30 calendar days of delivery",
                        corpus_tier=CorpusTier.POLICY_MANUAL,
                    ),
                    Citation(
                        doc_id="POL-RET-EU-001",
                        title="EU Consumer Return & Refund Policy",
                        section="Hallucinated",
                        quote="90 days free cash bonus",
                        corpus_tier=CorpusTier.POLICY_MANUAL,
                    ),
                ],
                chunks,
            )
            assert checked[0].verified is True
            assert checked[1].verified is False

            # Idempotency uniqueness on ActionProposal (INV-04)
            now = datetime.now(timezone.utc)
            p1 = ActionProposal(
                session_id="s-1",
                customer_id="cust-de-101",
                order_id="ORD-1001",
                action_type=ActionType.ISSUE_REFUND,
                amount_eur=39.90,
                idempotency_key="idem-key-123456",
                expires_at=now + timedelta(minutes=15),
            )
            p2 = p1.model_copy(update={"proposal_id": "different-id-should-not-duplicate"})
            saved1 = repo.create_proposal(p1)
            saved2 = repo.create_proposal(p2)
            assert saved1.proposal_id == saved2.proposal_id

            # GDPR erasure retains anonymized AuditEvents (FR-16)
            repo.append_audit_event(
                AuditEvent(
                    session_id="s-1",
                    customer_id_hash=hash_identifier("cust-de-101"),
                    order_id="ORD-1001",
                    action_type="ISSUE_REFUND",
                    decision="AUTO_EXECUTED",
                    idempotency_key="idem-key-123456",
                )
            )
            sid = repo.create_session("cust-de-101", "DE")
            assert repo.get_session(sid) is not None
            purge_stats = repo.purge_customer_pii("cust-de-101")
            assert purge_stats["deleted_sessions"] == 1
            assert repo.get_customer("cust-de-101").full_name == "[GDPR_ERASED]"
            assert len(repo.list_audit_events(order_id="ORD-1001")) == 1
        finally:
            repo.close()
