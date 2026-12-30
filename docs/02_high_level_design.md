# 02. High-Level Design (HLD)

- **Document ID:** `SPEC-HLD-002`
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md)

---

## 1. Design Philosophy

1. **LLM as Untrusted Reasoner, Gateway as Authority:** Gemini understands natural language intent, synthesizes grounded answers, and invokes read/propose tools—while **server-side Python/SQL code** enforces customer ownership, policy math, idempotency, and monetary caps.
2. **Dual-Corpus Separation:** Authoritative policies and product manuals (`Tier 1`) are isolated from noisy, PII-laden historical support tickets (`Tier 2`).
3. **Latency-First Hot Path:** Every millisecond in the `3.0s` p95 budget is accounted for using parallel retrieval, cached policy context, regional Flash inference, and SSE token streaming.
4. **Two-Phase Action Safety:** Write operations (`issue_refund`, `update_shipping_address`) never execute silently inside a model turn; they produce a signed `ActionProposal` requiring explicit customer confirmation, followed by deterministic validation and HITL routing above `€50`.

---

## 2. Logical System Overview

```mermaid
flowchart TB
    Cust["Customer Browser (Chat + Action Cards)"]
    Sup["Human Support Supervisor (HITL Console)"]

    subgraph Edge["EU Edge Security"]
        GLB["Global HTTPS LB"]
        Armor["Cloud Armor WAF + Rate Limit"]
        IAP["Identity-Aware Proxy (Supervisor)"]
    end

    subgraph App["EU Cloud Run Services (europe-west1)"]
        BFF["web-bff (UI, JWT/IAP Auth, SSE Proxy)"]
        Agent["support-agent (Google ADK + Guardrails)"]
        Ingest["ingestion-service (Chunking + Cloud DLP + Indexing)"]
        Gateway["orders-gateway (PolicyEngine + OMS/Payments + HITL Pub)"]
        HitlWorker["hitl-worker (Pub/Sub Consumer + Escalation Queue)"]
    end

    subgraph AI["Vertex AI (EU Regional Only)"]
        Gemini["Gemini 2.5 Flash / Pro + Context Cache"]
        Embed["Text Embeddings + Ranking API"]
        ArmorAI["Model Armor (Input/Output Screen)"]
    end

    subgraph Data["EU Data & Messaging"]
        SQL[("Cloud SQL PostgreSQL + pgvector + tsvector")]
        GCS[("GCS EU Bucket (Policies, Manuals, Audit Exports)")]
        DLP["Cloud DLP (PII Inspect & De-identify)"]
        PS["Cloud Pub/Sub (hitl-escalations + DLQ)"]
    end

    Cust --> GLB --> Armor --> BFF
    Sup --> GLB --> Armor --> IAP --> BFF

    BFF -->|"SSE turns"| Agent
    BFF -->|"Confirmed action"| Gateway
    BFF -->|"Supervisor approve/reject"| HitlWorker

    Agent --> ArmorAI
    Agent --> Gemini
    Agent -->|"Hybrid search"| SQL
    Agent -->|"Read tools / Propose write"| Gateway

    Ingest --> GCS
    Ingest --> DLP
    Ingest --> Embed
    Ingest --> SQL

    Gateway --> SQL
    Gateway -->|"Escalated > €50"| PS --> HitlWorker
    HitlWorker --> SQL
```

---

## 3. Dual-Corpus Grounding & Retrieval Architecture (2M Document Design)

### 3.1 Why Split Policies from Ticket History?
At 2,000,000 internal documents, naive RAG causes three failure modes:
1. **Policy Drift:** An old 2023 support ticket saying *"we made a one-time exception for 60 days"* outranks the current 2026 30-day return policy.
2. **PII Leakage:** Ticket histories contain customer names, emails, addresses, and IBANs.
3. **Indirect Prompt Injection:** Malicious text stored in an old customer ticket can hijack the model when retrieved into context.

### 3.2 Two-Tier Corpus Pipeline

| Dimension | Tier 1: Policies & Product Manuals | Tier 2: Historical Support Tickets |
| :--- | :--- | :--- |
| **Authority** | **Authoritative** (binding rules & specs) | **Advisory** (troubleshooting precedent only) |
| **PII Risk** | Low (internal docs) | **High** (scrubbed via Cloud DLP before embedding) |
| **Access Filter** | `country`, `locale`, `sku`, `active=true` | `country`, `active=true`, plus `customer_id` ACL for personal history |
| **Freshness** | Versioned (`version`, `effective_date`); prior version flipped `active=false` immediately | Append-only anonymized resolution summaries |
| **Prompt Isolation** | `<policy_doc id="..." version="...">` | `<retrieved_ticket id="..." trust="untrusted">` |

### 3.3 Hybrid Retrieval + Reciprocal Rank Fusion (RRF)
Retail queries mix natural language (*"my blender motor smells burnt after 3 weeks"*) with exact identifiers (*"SKU-9921-EU"*, *"Error E42"*). Pure vector search struggles with exact SKU/error codes; pure BM25 struggles with synonyms.
1. **Parallel Search:** Run top-25 **pgvector cosine** search and top-25 **PostgreSQL `tsvector` GIN** full-text search (filtered by `active=true` and `country`) in one SQL query or concurrent tasks.
2. **RRF Merge + Rerank:** Fuse via Reciprocal Rank Fusion (`1 / (60 + rank)`), boost Tier 1 over Tier 2 (`1.5x` weight for policy questions), and optionally rerank top-20 -> top-5 with Vertex AI Ranking API (EU).
3. **Citation Verification:** Post-generation, `CitationVerifier` validates every cited `doc_id` and `quote` against the turn's retrieved chunk set before emitting the final SSE `done` payload.

---

## 4. Sub-3s p95 Latency Budget & Execution Flow

To guarantee `p95 <= 3.0s` (`NFR-01`), the hot path avoids sequential LLM round-trips wherever possible:

```mermaid
sequenceDiagram
    autonumber
    participant UI as Customer UI
    participant BFF as web-bff
    participant Guard as PromptGuard + DLP
    participant Ret as Hybrid Retriever (SQL)
    participant LLM as Gemini 2.5 Flash (EU, Cached)
    participant GW as OrdersGateway

    UI->>BFF: POST /turns (JWT + message)
    BFF->>Guard: Screen input & mask PII (~100ms)
    par Parallel Context Hydration
        BFF->>Ret: Hybrid search policies + scrubbed tickets (~250ms)
        BFF->>GW: Fetch active customer orders summary (~120ms)
    end
    BFF->>LLM: Stream prompt (cached policies + chunks + orders)
    Note over LLM: First token at ~550ms (TTFT)
    LLM-->>UI: SSE token stream starts (~900ms p95 total TTFT)
    opt If customer requests refund/update
        LLM->>GW: Tool call propose_refund(order_id, reason)
        GW-->>LLM: ActionProposal (PROPOSED, idempotency_key)
        LLM-->>UI: SSE action_proposal card + concise summary
    end
```

### Latency Controls
- **Zero-hop Order Summary Hydration:** Pre-fetch the customer's recent 3–5 order IDs/statuses in parallel with retrieval so simple status questions don't pay a second LLM round-trip.
- **Vertex AI Context Caching:** Pin top-level global store policies & tool definitions in an EU regional Vertex AI Context Cache (updated on policy publish).
- **Streaming SSE:** Customer sees tokens starting `< 1.0s` p50 / `< 1.5s` p95; full response completes `< 3.0s` p95.
- **Timeout Circuit Breakers:** Retriever budget `450ms`; Ranking API fallback (skip reranker if `> 300ms`, use RRF top-5 directly).

---

## 5. Safe Action Execution & State Machine

### 5.1 Two-Step Confirmation & Deterministic Policy Gate
1. **Step 1 — Proposal (`PROPOSED`):**
   - Gemini invokes `propose_refund(order_id, reason)` or `propose_address_update(order_id, new_address)`.
   - `OrdersGateway` ignores any `customer_id` argument and resolves `customer_id` from the verified session JWT (`INV-02`).
   - `PolicyEngine` checks deterministic rules:
     - Ownership: `order.customer_id == customer_id`
     - Refund window: `(now - order.delivered_at).days <= policy_window_days`
     - Status: Refund requires `DELIVERED`; address update requires `PLACED` or `PROCESSING`
     - Exclusions: Non-returnable SKU flags
   - If ineligible, returns structured denial reason (grounded in policy ID) so Gemini explains why.
   - If eligible, persists `ActionProposal` (`status=PROPOSED`, `expires_at=+15m`, `idempotency_key`) and emits an interactive confirmation card to the UI.
2. **Step 2 — Confirmation (`confirm_action`):**
   - User clicks **Confirm** in UI -> `POST /api/v1/customer/actions/{proposal_id}/confirm`.
   - `OrdersGateway` validates JWT ownership, expiration, and `idempotency_key`.
   - **Branch A (`amount_eur <= 50.00` and `risk_flags == []`):** Marks `AUTO_EXECUTED`, updates order/refund ledger atomically in one DB transaction, writes `AuditEvent`.
   - **Branch B (`amount_eur > 50.00` or `risk_flags != []`):** Marks `PENDING_HUMAN_REVIEW`, publishes `HitlEscalationEvent` to Cloud Pub/Sub (`hitl-escalations`), and tells customer a specialist is reviewing within SLA.

```mermaid
stateDiagram-v2
    [*] --> PROPOSED: PolicyEngine pre-check passed
    PROPOSED --> EXPIRED: TTL 15m elapsed
    PROPOSED --> CANCELLED: Customer cancels
    PROPOSED --> AUTO_EXECUTED: Confirmed & amount <= 50 EUR & low risk
    PROPOSED --> PENDING_HUMAN_REVIEW: Confirmed & amount > 50 EUR or risk flag
    PENDING_HUMAN_REVIEW --> APPROVED_BY_HUMAN: Supervisor approves in HITL Console
    PENDING_HUMAN_REVIEW --> REJECTED_BY_HUMAN: Supervisor rejects with reason
    AUTO_EXECUTED --> [*]
    APPROVED_BY_HUMAN --> [*]
    REJECTED_BY_HUMAN --> [*]
```

---

## 6. Guardrails & PII Safety Flow

1. **Ingress Guard (`PromptGuard`):**
   - Scans customer message with Model Armor (EU) / regex injection rules.
   - Escapes XML delimiters (`<untrusted_user>`, `<retrieved_ticket>`) so neither user prompts nor old ticket bodies can break out of data blocks.
2. **DLP Scrubbing (`DlpService`):**
   - **At Ingestion:** Strips PII from historical tickets before embedding/storage.
   - **Before Logging / Analytics:** Scrubs PII from transcripts before writing to Cloud Logging or supervisor audit exports.
3. **Egress / Tool Guard:**
   - Validates tool arguments with strict Pydantic schemas; rejects unknown fields or cross-customer order IDs with `403`/`PolicyDenied`.
