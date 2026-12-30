# 03. C4 Architecture Diagrams

- **Document ID:** `SPEC-C4-003`
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md), [02_high_level_design.md](02_high_level_design.md)

---

## Level 1: System Context Diagram

```mermaid
flowchart TB
    Cust["Customer [Person] - Asks product/policy questions and requests refunds or order updates"]
    Sup["Support Supervisor [Person] - Reviews escalated > 50 EUR refunds and audits transcripts"]
    Admin["Knowledge Admin [Person] - Publishes updated policies, manuals, and ticket batches"]

    Sys["E-Commerce Support Assistant [Software System on GCP EU] - Grounded RAG support, safe transactional actions, and HITL escalation"]

    IdP["Corporate IdP [External] - OIDC/IAP authentication for internal supervisors"]
    OMS["Enterprise OMS & Payment Ledger [External/Simulated] - Order status, shipments, and refund settlement"]
    Vertex["Vertex AI EU [External GCP] - Gemini 2.5 Flash/Pro, Embeddings, Ranking, Model Armor"]

    Cust -->|"Chat & action confirmation [HTTPS / SSE]"| Sys
    Sup -->|"Approves/rejects escalations [HTTPS via IAP]"| Sys
    Admin -->|"Uploads policies & manuals [HTTPS via IAP]"| Sys

    Sys -->|"Authenticates staff [OIDC]"| IdP
    Sys -->|"Executes validated order/refund mutations [REST + Idempotency Key]"| OMS
    Sys -->|"Inference, embeddings & guardrails [EU Private Google Access]"| Vertex
```

---

## Level 2: Container Diagram (EU Cloud Run Microservices)

```mermaid
flowchart TB
    Cust["Customer Browser"]
    Sup["Support Supervisor Browser"]

    subgraph Edge["EU Edge Boundary"]
        GLB["Global HTTPS Load Balancer"]
        Armor["Cloud Armor [WAF + Rate Limit]"]
        IAP["Identity-Aware Proxy"]
    end

    subgraph Compute["EU Cloud Run Containers (europe-west1)"]
        BFF["web-bff [FastAPI + Jinja2/HTMX] - Auth gateway, SSE proxy, confirmation UI, HITL console"]
        Agent["support-agent [FastAPI + Google ADK] - PromptGuard, Hybrid Retriever, Gemini Flash/Pro"]
        Gateway["orders-gateway [FastAPI] - Deterministic PolicyEngine, Idempotency, OMS writes"]
        Ingest["ingestion-service [FastAPI Worker] - Chunker, Cloud DLP redactor, Embedder"]
        Hitl["hitl-worker [FastAPI Pub/Sub Worker] - Processes escalated refund tasks"]
    end

    subgraph Data["EU Private Data Plane"]
        SQL[("Cloud SQL PostgreSQL 16 + pgvector + tsvector")]
        GCS[("Cloud Storage EU Bucket")]
        PS["Cloud Pub/Sub [hitl-escalations + DLQ]"]
        Secrets["Secret Manager"]
    end

    subgraph AI["Vertex AI EU"]
        Vertex["Gemini 2.5 Flash/Pro + Context Cache + Model Armor"]
        DLP["Cloud DLP"]
    end

    Cust --> GLB --> Armor --> BFF
    Sup --> GLB --> Armor --> IAP --> BFF

    BFF -->|"OIDC internal"| Agent
    BFF -->|"OIDC internal"| Gateway
    BFF -->|"OIDC internal"| Hitl
    BFF -->|"OIDC internal"| Ingest

    Agent --> Vertex
    Agent --> SQL
    Agent -->|"Read / Propose"| Gateway

    Ingest --> GCS
    Ingest --> DLP
    Ingest --> Vertex
    Ingest --> SQL

    Gateway --> SQL
    Gateway --> PS --> Hitl
    Hitl --> SQL

    BFF -.-> Secrets
    Gateway -.-> Secrets
```

---

## Level 3: Component Diagram — `support-agent` & `orders-gateway`

```mermaid
flowchart LR
    subgraph SupportAgent["support-agent Container"]
        PG["PromptGuard - Model Armor + XML delimiter escaping"]
        HR["HybridRetriever - Parallel pgvector + tsvector + RRF + ACL filter"]
        ADK["CustomerSupportAgent (ADK LlmAgent) - Cached policies + Flash streaming"]
        CV["CitationVerifier - Validates Tier-1 doc_id & quote grounding"]
    end

    subgraph OrdersGateway["orders-gateway Container"]
        AuthBind["SessionAuthBinder - Extracts customer_id from JWT"]
        PE["PolicyEngine - Ownership, 30-day window, SKU exclusions, 50 EUR cap"]
        Idem["IdempotencyStore - Unique key ledger guard"]
        Audit["AuditLogger - Immutable AuditEvent + DLP scrub"]
        Pub["HitlPublisher - Publishes > 50 EUR escalations to Pub/Sub"]
    end

    PG --> HR --> ADK --> CV
    ADK -->|"read_order / propose_refund / propose_address"| AuthBind --> PE --> Idem --> Audit
    PE -->|"amount > 50 EUR"| Pub
```

---

## Level 4: Core Domain Model Relationships

```mermaid
classDiagram
    class Customer {
        +string customer_id
        +string country_code
        +string email_hash
        +int refunds_last_30d
    }
    class Order {
        +string order_id
        +string customer_id
        +string status
        +float total_eur
        +string country_code
        +datetime delivered_at
        +list~OrderItem~ items
    }
    class KnowledgeChunk {
        +string chunk_id
        +string doc_id
        +string corpus_tier
        +string country_code
        +bool active
        +int version
        +string content
        +vector embedding
    }
    class ActionProposal {
        +string proposal_id
        +string session_id
        +string customer_id
        +string order_id
        +string action_type
        +float amount_eur
        +string idempotency_key
        +string status
        +list~string~ risk_flags
    }
    class HitlReviewTask {
        +string task_id
        +string proposal_id
        +string status
        +string reviewer_email
        +string decision_notes
    }
    Customer "1" --> "*" Order
    Order "1" --> "*" ActionProposal
    ActionProposal "1" --> "0..1" HitlReviewTask
```
