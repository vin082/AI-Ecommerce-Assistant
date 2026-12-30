# ADR-002: Dual-Corpus Hybrid RAG (`pgvector` + `tsvector`), Cloud DLP & Safe Action Gateway

- **Status:** Accepted
- **Date:** 2026-12-18
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md) (`INV-02`..`INV-07`, `FR-01`..`FR-15`)

---

## 1. Context
1. **Retrieval Quality & Governance at 2M Docs:** Retail queries combine natural language symptoms with exact SKU/error codes, while historical support tickets contain PII, stale exceptions, and indirect prompt-injection risk.
2. **Safe Financial Mutations:** Issuing refunds and updating shipping addresses cannot rely on prompt adherence alone.
3. **Learning Cost Control:** The project must run at `$0` locally and near-zero cost on personal GCP accounts while demonstrating true production patterns.

---

## 2. Decisions
1. **Dual-Corpus Hybrid Retrieval on PostgreSQL (`pgvector` + `tsvector`):**
   - Separate `POLICY_MANUAL` (Tier 1, authoritative, versioned `active` flag) from `HISTORICAL_TICKET` (Tier 2, advisory, `customer_scope_id` ACL).
   - Use **Cloud SQL PostgreSQL 16 + `pgvector` + GIN `tsvector`** with Reciprocal Rank Fusion (RRF) in GCP (and SQLite FTS5 + Python cosine similarity locally under `USE_MOCK_LLM=true`).
   - *Why over Vertex AI Search / AlloyDB for this project:* Teaches exact SQL hybrid retrieval, ACL filtering, and versioned invalidation directly while keeping GCP learning costs minimal (`db-f1-micro` or Path A SQLite). *(Production 2M-doc note: AlloyDB ScaNN or Vertex AI Search EU drops in behind the same `Retriever` protocol.)*
2. **Cloud DLP Pre-Ingestion & Pre-Log Scrubbing:**
   - Every Tier-2 ticket is de-identified via **Cloud DLP** (`inspect_content` / `deidentify_content` in EU) before chunk storage or embedding generation.
3. **Deterministic `OrdersGateway` + Two-Step Confirmation + Idempotency + Pub/Sub HITL:**
   - LLM tools only **read** (`lookup_order`) or **propose** (`propose_refund`, `propose_address_update`).
   - `OrdersGateway` binds `customer_id` from the session JWT (`INV-02`), validates rules in `PolicyEngine`, requires explicit UI confirmation, enforces `idempotency_key` uniqueness (`INV-04`), and routes refunds `> €50` or risk-flagged requests to **Cloud Pub/Sub (`hitl-escalations`)** for supervisor approval (`INV-05`).

---

## 3. Consequences
- **Positive:** Eliminates cross-customer IDOR, duplicate refunds, stale ticket overrides, and PII leakage into vector indexes—even if Gemini is prompt-injected.
- **Negative / Mitigation:** Requires maintaining a clean `Retriever` interface so swapping Cloud SQL `pgvector` for AlloyDB ScaNN or Vertex AI Search at 2M-doc scale requires zero changes to `support-agent`.
