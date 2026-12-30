# 08. Phased Spec-Driven Implementation Plan

- **Document ID:** `SPEC-PLAN-008`
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md) through [07_adr_002_dual_corpus_and_safe_actions.md](07_adr_002_dual_corpus_and_safe_actions.md)

---

## Delivery Roadmap

```mermaid
flowchart LR
    P0["Phase 0: Contracts, Models & Local Test Harness"] --> P1["Phase 1: Local SDD MVP & 8 Red-Team Evals"]
    P1 --> P2["Phase 2: EU Path A Single-Service Cloud Run Deploy"]
    P2 --> P3["Phase 3: Full EU Microservices (Cloud SQL pgvector + DLP + Pub/Sub HITL)"]
```

---

## Phase 0: Contract & Skeleton Foundation
- **Deliverables:**
  - `ecom_support/models.py` implementing all Pydantic schemas from `SPEC-CON-005`
  - `ecom_support/config.py` with `check_eu_residency()` (`INV-01`)
  - `ecom_support/policy_engine.py` implementing deterministic refund & address-update rules
  - `ecom_support/dlp.py` (Cloud DLP client + deterministic offline regex scrubber)
  - `ecom_support/storage.py` (SQLAlchemy schema with `idempotency_key` unique constraint & hybrid search index)
- **Exit Criteria:** Unit tests validate every invariant (`INV-01`..`INV-07`) against `PolicyEngine` and `DlpService`.

## Phase 1: Local SDD MVP & Red-Team Evaluation Gate (`$0` Cost)
- **Deliverables:**
  - Seed dataset of synthetic EU retail policies, product manuals, sample customer orders, and PII-containing mock tickets
  - `services/ingestion/` (Tier 1 vs. Tier 2 chunking, policy version superseding, PII scrubbing)
  - `services/orders_gateway/` (`lookup_order`, `propose_refund`, `propose_address_update`, `confirm_action` with idempotency)
  - `services/support_agent/` (ADK `LlmAgent`, `PromptGuard`, `HybridRetriever`, `CitationVerifier`, `MockLLMClient`)
  - `services/web_bff/` (Customer SSE Chat UI with Confirm/Cancel Action Cards + Supervisor HITL Console)
  - `evals/run_evals.py` implementing `EVAL-01` through `EVAL-08`
- **Exit Criteria:** `pytest -q` and `python evals/run_evals.py` pass 100% deterministically.

## Phase 2: EU Path A Cloud Run Learning Deploy (Low-Cost Live GCP)
- **Deliverables:**
  - `Dockerfile` + `deploy/cloudbuild.path-a.yaml` deploying `web-bff` in `europe-west1` (`min-instances=0`, `max-instances=1`)
  - Live EU Vertex AI Gemini (`LOCATION=europe-west1`), EU GCS bucket, Secret Manager secrets, and Cloud DLP enabled
- **Exit Criteria:** Live chat grounded in seeded EU policies, live DLP scrubbing verified, and interactive `< €50` vs. `> €50` refund flows tested end-to-end in GCP.

## Phase 3: Full EU Microservices Production Hardening
- **Deliverables:**
  - Terraform IaC (`infra/terraform/`) for EU Cloud SQL (`pgvector` + `tsvector`), EU Pub/Sub (`hitl-escalations` + DLQ), Artifact Registry (`europe-west1`), Cloud Armor WAF, and Org Policy / VPC-SC templates
  - `deploy/cloudbuild.yaml` deploying all 5 Cloud Run services (`web-bff`, `support-agent`, `orders-gateway`, `ingestion-service`, `hitl-worker`)
  - Cloud Trace latency span dashboards verifying `p95 <= 3.0s`
- **Exit Criteria:** End-to-end Pub/Sub HITL escalation verified in GCP; `evals/run_evals.py` gating Cloud Build; teardown script tested to avoid idle Cloud SQL charges.
