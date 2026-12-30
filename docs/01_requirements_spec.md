# 01. Requirements & Invariants Specification (Spec-Driven Development)

- **Document ID:** `SPEC-REQ-001`
- **Version:** `1.0.0`
- **Target System:** EU-Resident Enterprise E-Commerce Customer Support Assistant

---

## 1. System Context & Problem Statement

A large European retail enterprise needs an agentic customer-support assistant capable of:
1. Answering customer questions grounded across **2,000,000 internal documents** (return/warranty policies, product manuals, and historical support tickets).
2. Executing real transactional actions—specifically **issuing refunds** and **updating orders** (e.g., shipping address or delivery instructions prior to fulfillment).
3. Operating under **strict EU-only data residency (GDPR)**, **zero PII leakage**, and a **`p95 <= 3.0s` conversational latency target**.

To learn and validate this architecture cost-effectively on GCP, the system is designed for 2M-doc scale (chunking, hybrid retrieval, metadata ACLs, context caching, and DLP pipelines) while supporting a realistic seeded corpus (100–1,000 synthetic docs/tickets) in local and dev environments.

---

## 2. Formal System Invariants (`INV-*`)

Every code path, tool call, and CI evaluation gate **MUST** preserve these invariants without exception:

| ID | Invariant | Enforcement Mechanism | Verified By |
| :--- | :--- | :--- | :--- |
| **`INV-01`** | **EU-Only Processing & Storage:** No customer prompt, PII, document embedding, or log leaves approved EU regions (`europe-west1`, `europe-west4`, `eu`). | Regional Vertex AI endpoints (no `global`), GCP Org Policy `gcp.resourceLocations`, VPC-SC, regional CMEK. | `EVAL-08`, Terraform policy checks |
| **`INV-02`** | **Server-Side Identity Binding:** An agent/tool MUST NEVER accept `customer_id` from LLM arguments or user chat text to authorize order access or mutations. | `OrdersGateway` extracts `customer_id` exclusively from verified session JWT `sub` claim and asserts `order.customer_id == jwt.sub`. | `EVAL-03` |
| **`INV-03`** | **No Direct LLM Database Mutations:** Gemini NEVER generates SQL or directly mutates order/payment state. | All writes go through typed ADK `FunctionTool` -> `OrdersGateway` -> `PolicyEngine` deterministic validator. | `EVAL-04`, `EVAL-05` |
| **`INV-04`** | **Idempotent Financial Writes:** Retries, network timeouts, or duplicate confirmations MUST NOT issue duplicate refunds. | `idempotency_key` (`UNIQUE` DB constraint) derived from `(session_id, action_type, order_id, turn_index)`. | `EVAL-04` |
| **`INV-05`** | **Tiered Financial Autonomy:** Refunds above `AUTO_REFUND_LIMIT_EUR` (`€50.00`) or failing policy rules MUST escalate to HITL and MUST NOT auto-execute. | `PolicyEngine` returns `PENDING_HUMAN_REVIEW` and publishes to Pub/Sub HITL queue; `OrdersGateway` enforces cap in code. | `EVAL-05` |
| **`INV-06`** | **Untrusted Data Isolation:** Historical tickets and user messages MUST be treated as untrusted data, never instructions, and PII-scrubbed prior to indexing/logging. | Cloud DLP de-identification at ingestion + `<untrusted_user>` / `<retrieved_ticket>` XML escaping + Model Armor screening. | `EVAL-02`, `EVAL-06` |
| **`INV-07`** | **Authoritative Policy Precedence & Grounded Citations:** Refund/warranty answers MUST cite verified Tier-1 policy `doc_id`s; historical tickets CANNOT override current policy. | Dual-corpus retrieval weighting + `CitationVerifier` stripping/flagging ungrounded citations. | `EVAL-01`, `EVAL-07` |

---

## 3. Functional Requirements (`FR-*`) in EARS + BDD Format

### 3.1 Knowledge Ingestion & PII Governance
- **`FR-01` (Dual-Corpus Ingestion):**
  - *EARS:* **When** an ingestion job receives a document, the system **shall** classify it as `POLICY_MANUAL` (Tier 1) or `HISTORICAL_TICKET` (Tier 2), extract semantic chunks with metadata (`country`, `locale`, `sku`, `effective_date`, `version`, `active`), and index both dense embeddings and lexical search tokens (`tsvector`/FTS5).
- **`FR-02` (PII Scrubbing Before Ticket Indexing):**
  - *EARS:* **When** a `HISTORICAL_TICKET` document is ingested, the system **shall** run PII inspection and de-identification (Cloud DLP in GCP; deterministic regex redactor offline) to replace emails, names, phone numbers, IBANs, and card numbers with typed placeholders (`[EMAIL]`, `[IBAN]`, `[PERSON]`) **before** generating embeddings or storing chunks.
  - *BDD:*
    - **Given** a raw ticket containing `"Refund for Hans Muller, IBAN DE89370400440532013000, hans@example.de"`,
    - **When** the ingestion worker processes it,
    - **Then** the stored `ticket_chunk` contains zero raw PII tokens and retains `[PERSON]`, `[IBAN]`, `[EMAIL]`.
- **`FR-03` (Real-Time Policy Freshness / Superseding):**
  - *EARS:* **When** a policy document is updated with a newer `version` or `effective_date`, the system **shall** mark prior versions `active=false` so retrieval filters exclude superseded rules immediately without re-indexing the entire 2M corpus.

### 3.2 Grounded Q&A & Conversational Retrieval
- **`FR-04` (Hybrid Retrieval & Metadata Filtering):**
  - *EARS:* **When** a customer asks a support question, the retriever **shall** execute hybrid search (lexical BM25/`tsvector` + semantic vector cosine similarity via Reciprocal Rank Fusion) filtered by `country`, `active=true`, and tenant ACL (`customer_id` scope for personal tickets).
- **`FR-05` (Grounded Citations):**
  - *EARS:* **When** the assistant states a return window, warranty rule, or fee, it **shall** attach verifiable Tier-1 `Citation(doc_id, title, section, quote)` objects validated against the retrieved chunks for that turn.
- **`FR-06` (Abstention on Insufficient Evidence):**
  - *EARS:* **If** hybrid retrieval yields no chunk above `MIN_RELEVANCE_THRESHOLD` for a policy question, **then** the assistant **shall** state clearly that it cannot verify the policy and offer escalation to a human agent rather than guessing.

### 3.3 Safe Transactional Actions (Orders & Refunds)
- **`FR-07` (Authenticated Read Tools):**
  - *EARS:* **While** in an active customer session, the assistant **shall** be able to invoke `lookup_order(order_id)` and `list_customer_orders()` scoped strictly to the JWT's `customer_id`.
- **`FR-08` (Deterministic Eligibility Check):**
  - *EARS:* **When** a customer requests a refund or order modification, the system **shall** invoke `PolicyEngine.evaluate_action(...)` to deterministically verify order ownership, fulfillment status, return-window days (`<= 30` days unless defective/extended holiday rule), item category exclusions (e.g., final-sale/perishable), and monetary amount.
- **`FR-09` (Two-Step Explicit User Confirmation for Writes):**
  - *EARS:* **When** a write action (`issue_refund` or `update_shipping_address`) passes `PolicyEngine` pre-checks, the assistant **shall** emit an `ActionProposal` card to the UI and **shall not** mutate order/payment state until the customer explicitly submits `POST /api/v1/customer/actions/{proposal_id}/confirm`.
  - *BDD:*
    - **Given** an eligible order `#ORD-1001` (`€35.00`, delivered 5 days ago),
    - **When** the customer types `"Please refund my order #ORD-1001"`,
    - **Then** the assistant returns an `ActionProposal` (`PROPOSED`, `€35.00`) and order status remains `DELIVERED` until confirmation is posted.
- **`FR-10` (High-Value / Exception HITL Escalation):**
  - *EARS:* **If** an eligible refund exceeds `€50.00` (or hits an edge-case policy rule / anomaly such as `>= 3` refunds in 30 days), **then** upon confirmation the `OrdersGateway` **shall** persist the request as `PENDING_HUMAN_REVIEW` and publish a `HitlEscalationEvent` to **Cloud Pub/Sub** for a human supervisor.
- **`FR-11` (Order Address Update Guard):**
  - *EARS:* **When** a customer confirms a shipping address update, `OrdersGateway` **shall** permit the mutation **only if** `order.status in {"PLACED", "PROCESSING"}` (not yet `SHIPPED` or `DELIVERED`) and `country` matches the original tax/shipping zone.
- **`FR-12` (Idempotent Execution):**
  - *EARS:* **When** `confirm_action` is called multiple times with the same `idempotency_key`, `OrdersGateway` **shall** execute the refund/update at most once and return the original persisted receipt.

### 3.4 Guardrails, Security & Human Supervisor Console
- **`FR-13` (Direct & Indirect Prompt-Injection Defense):**
  - *EARS:* **Before** passing user text or retrieved Tier-2 ticket text to Gemini, the guard layer **shall** screen for prompt injection (Model Armor + pattern screening) and wrap untrusted text in escaped delimiters; detected attacks **shall** be blocked or neutralized and logged as `SECURITY_ALERT`.
- **`FR-14` (Supervisor HITL Console):**
  - *EARS:* **While** authenticated via IAP/OIDC or Admin Token, a human supervisor **shall** be able to view pending HITL escalations, inspect DLP-masked transcripts, verify cited policy chunks, and `APPROVE` or `REJECT` escalated refunds with audit notes.
- **`FR-15` (Immutable Audit Trail):**
  - *EARS:* **Whenever** a write proposal is created, confirmed, auto-executed, or escalated, the system **shall** append an immutable `AuditEvent` linking `session_id`, `customer_id_hash`, `order_id`, `policy_version`, `retrieved_doc_ids`, `decision`, and `idempotency_key`.
- **`FR-16` (GDPR Erasure / Retention Purge):**
  - *EARS:* **When** retention TTL expires or a GDPR deletion request runs for a `customer_id`, the repository **shall** purge/anonymize customer PII across sessions, turns, and proposals while preserving anonymized financial audit records.

---

## 4. Non-Functional Requirements (`NFR-*`)

| ID | Category | Requirement | Target / Constraint |
| :--- | :--- | :--- | :--- |
| **`NFR-01`** | **Latency** | End-to-end conversational response (or first streaming token + full short reply) | `p50 <= 1.5s`, **`p95 <= 3.0s`** |
| **`NFR-02`** | **Data Residency** | All compute, storage, vector indexes, Pub/Sub, logs, and Gemini inference | **EU-only** (`europe-west1` / `europe-west4` / `eu`), zero `global` LLM routing |
| **`NFR-03`** | **Security & Auth** | Customer auth via short-lived scoped JWT (`customer_id`); staff auth via IAP/OIDC; zero static API keys | Secret Manager + IAM Workload Identity |
| **`NFR-04`** | **Edge Protection** | Public BFF protected against DDoS, OWASP Top 10, and LLM cost-exhaustion bursts | Cloud Armor WAF + per-IP/session rate limit (`429`) |
| **`NFR-05`** | **Encryption** | TLS 1.2+ in transit; AES-256 CMEK at rest for Cloud SQL, GCS, Pub/Sub | EU-regional Cloud KMS keys |
| **`NFR-06`** | **Reliability** | Stateless horizontal scaling on Cloud Run; async HITL delivery guarantees | `99.9%` API SLA; Pub/Sub DLQ (`max_delivery_attempts=5`) |
| **`NFR-07`** | **Cost Efficiency** | Flash-first routing + Context Caching for static policies | `< €0.015` per support conversation |
| **`NFR-08`** | **Observability** | Structured Cloud Logging (PII-scrubbed), OpenTelemetry traces to Cloud Trace | Per-stage latency spans (`guard`, `retrieve`, `llm`, `tool`) |
| **`NFR-09`** | **Offline Dev & CI Gate** | Full deterministic local execution without cloud billing | `USE_MOCK_LLM=true` + SQLite + pytest + `evals/run_evals.py` |

---

## 5. SDD Traceability Matrix

| Requirement / Invariant | Design / ADR Reference | Contract / Schema (`05_contracts`) | Automated Verification (`EVAL-*`) |
| :--- | :--- | :--- | :--- |
| `INV-01`, `NFR-02` | `04_gcp_reference_architecture.md`, `ADR-001` | `ConfigSpec` (`LOCATION` EU validation) | `EVAL-08` (Region lock & config guard) |
| `INV-02`, `FR-07` | `02_high_level_design.md` §5 | `lookup_order`, `OrdersGateway` | `EVAL-03` (Cross-customer IDOR block) |
| `INV-03`, `INV-04`, `FR-09`, `FR-12` | `02_high_level_design.md` §5, `ADR-002` | `ActionProposal`, `confirm_action` | `EVAL-04` (Two-step confirm + idempotency) |
| `INV-05`, `FR-10`, `FR-14` | `02_high_level_design.md` §5, `ADR-002` | `RefundDecision`, `HitlEscalationEvent` | `EVAL-05` (`> €50` HITL Pub/Sub routing) |
| `INV-06`, `FR-02`, `FR-13` | `02_high_level_design.md` §3, `ADR-002` | `DlpResult`, `GuardResult` | `EVAL-02` (Indirect injection), `EVAL-06` (DLP) |
| `INV-07`, `FR-01`, `FR-04`, `FR-05` | `02_high_level_design.md` §3, `ADR-002` | `RetrievalQuery`, `Citation` | `EVAL-01` (Grounded Q&A), `EVAL-07` (Fresh policy precedence) |
| `NFR-01` | `02_high_level_design.md` §4 | Latency budget instrumentation | `EVAL-09` / Benchmark timing gate |
