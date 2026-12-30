# 04. EU-Only GCP Reference Architecture & Cost Guide

- **Document ID:** `SPEC-GCP-004`
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md) (`INV-01`, `NFR-02`..`NFR-08`)

---

## 1. Strict EU Data Residency Controls (`INV-01`)

Because GDPR / EU data residency forbids prompts, documents, embeddings, or logs from leaving Europe, every GCP service is pinned explicitly:

| Layer | GCP Service | Required EU Configuration | Guardrail / Enforcement |
| :--- | :--- | :--- | :--- |
| **Compute** | Cloud Run (2nd gen) | Region `europe-west1` (Belgium) or `europe-west4` (Netherlands) | Org Policy `constraints/gcp.resourceLocations = ["in:eu-locations"]` |
| **AI Inference & Embeddings** | Vertex AI Gemini + Embeddings | `LOCATION=europe-west1` (or `europe-west4`) — **never `global`** | `config.check_eu_residency()` fails fast at startup if `LOCATION` is non-EU |
| **Guardrails** | Vertex AI Model Armor | `MODEL_ARMOR_LOCATION=europe-west4` (or regional EU endpoint; verify regional GA availability, fallback to Cloud DLP + deterministic guards inside EU) | Fail-closed on input if provider unreachable in prod |
| **PII Redaction** | Cloud DLP (Sensitive Data Protection) | Regional endpoint `europe-west1` / `europe-west4` | Scrubs tickets pre-embedding & transcripts pre-log |
| **Database & Vectors** | Cloud SQL PostgreSQL 16 + `pgvector` | Region `europe-west1`, Private IP only via Direct VPC Egress | CMEK with EU Cloud KMS keyring; PITR backups in EU |
| **Object Storage** | Cloud Storage (GCS) | Single EU region `europe-west1` | `public_access_prevention=enforced`, `uniform_bucket_level_access=true`, CMEK |
| **Messaging** | Cloud Pub/Sub | Topic message storage policy restricted to `europe-west1` / `europe-west4` | `allowed_persistence_regions` in Terraform |
| **Perimeter** | VPC Service Controls + Cloud Armor | VPC-SC perimeter around Vertex AI, Cloud SQL, GCS, DLP, Secret Manager | Blocks data exfiltration outside EU project perimeter |

---

## 2. Production Cloud Run Topology vs. Learning Deployment Modes

Just like the Interview Assistant project, this codebase supports **three execution profiles** from the same Python domain core:

### Profile A — Offline Dev & CI Gate (`$0` GCP Cost)
- `USE_MOCK_LLM=true`, `DATABASE_URL=sqlite:///./ecom_local.db`, local FTS5 + cosine vector fallback, deterministic regex DLP, in-process `web-bff`.
- Runs `pytest` and `evals/run_evals.py` in `< 30s` on every commit.

### Profile B — Path A Single-Container GCP Learning Deploy (`~$0–$5/month` idle)
- Single Cloud Run service (`ecom-support-assistant` running `web-bff` in-process) in `europe-west1` (`min-instances=0`, `max-instances=1`).
- Connects to **live EU Vertex AI Gemini (`europe-west1`)**, **Cloud DLP**, and **EU GCS bucket**, using `/tmp/ecom_local.db` (ephemeral SQLite) so you pay **$0 for Cloud SQL** while practicing live Gemini function calling, context caching, and DLP.

### Profile C — Full EU Microservices Production Topology
- 5 Cloud Run services (`web-bff` external via GLB+Cloud Armor, `support-agent`, `orders-gateway`, `ingestion-service`, `hitl-worker` with `--ingress=internal` and IAM OIDC auth).
- **Cloud SQL PostgreSQL 16 (`pgvector` + `tsvector`)** via Direct VPC Egress (Private IP).
- **Cloud Pub/Sub** (`hitl-escalations` + `hitl-escalations-dlq` with push auth to `hitl-worker`).
- **Cloud Armor** WAF (`sqli-v33-stable`, `xss-v33-stable`) + per-IP rate limit (`40 req/min` on `/api/v1/customer/*/turns`).

---

## 3. IAM Least-Privilege Matrix

| Service Account | Allowed Roles / Permissions | Denied / Not Granted |
| :--- | :--- | :--- |
| `sa-web-bff` | `roles/run.invoker` (on internal services), `secretmanager.secretAccessor` (`customer-jwt-key`, `admin-access-token`) | No direct Vertex AI or payment write DB access |
| `sa-support-agent` | `roles/aiplatform.user`, `roles/modelarmor.user`, `roles/dlp.user`, `roles/cloudsql.client` (read-only retrieval + session tables), `roles/run.invoker` (on `orders-gateway`) | **No direct write access to `orders` or `refund_ledger` tables** |
| `sa-orders-gateway` | `roles/cloudsql.client` (orders/proposals/ledger), `roles/pubsub.publisher` (`hitl-escalations`) | No Vertex AI access (pure deterministic code) |
| `sa-ingestion` | `roles/storage.objectViewer`, `roles/dlp.user`, `roles/aiplatform.user` (embeddings), `roles/cloudsql.client` | No access to `orders` or `refund_ledger` |
| `sa-hitl-worker` | `roles/cloudsql.client` (HITL tasks & ledger settlement), `roles/dlp.user` | No Vertex AI access |

---

## 4. Supply Chain, Secrets & Observability

- **Artifact Registry:** EU repository `europe-west1-docker.pkg.dev/<project>/ecom-support`, vulnerability scanning enabled on push (`CRITICAL` CVEs block Cloud Build promotion).
- **Secret Manager (EU replication):**
  - `customer-jwt-signing-key`
  - `supervisor-admin-token`
  - `cloudsql-app-dsn`
  - `oms-webhook-hmac-secret`
- **Observability (PII-Safe):**
  - Cloud Trace OpenTelemetry spans per turn: `span.guard_ms`, `span.retrieve_ms`, `span.llm_ttft_ms`, `span.tool_ms`, `span.total_ms` to alert if `p95 > 3000ms`.
  - Cloud Logging emits structured JSON logs with **Cloud DLP masking** applied to message previews.
