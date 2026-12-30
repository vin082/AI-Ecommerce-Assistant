# E-Commerce Customer Support Representative (GCP + Gemini + Google ADK)

**Spec-Driven Development (SDD)** project for an EU-resident, PII-safe, **Enterprise E-Commerce Customer Support Assistant** (targeting `p95 <= 3.0s` latency) built on **Google Cloud Platform (GCP)**, **Vertex AI Gemini**, **Google ADK**, **Cloud DLP**, **Cloud SQL (`pgvector`)**, **Cloud Pub/Sub**, and **Cloud Run**.

---

## Quick Start (Local Zero-Cost MVP)

1. Copy `.env.example` to `.env` (defaults to `USE_MOCK_LLM=true` and SQLite for `$0` offline development).
2. Create a local virtual environment and install dependencies:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   ```
3. Run all unit tests and the 57-check Golden + Red-Team & BDD evaluation gate (50 golden cases + 7 red-team/BDD checks):
   ```powershell
   .\.venv\Scripts\pytest -q
   .\.venv\Scripts\python evals\run_evals.py
   ```
4. Start the Web BFF (Customer Chat + Supervisor HITL Console):
   ```powershell
   .\.venv\Scripts\uvicorn services.web_bff.app:app --reload --port 8081
   ```
   - Customer Chat UI: `http://127.0.0.1:8081/`
   - Supervisor HITL & Policy Console: `http://127.0.0.1:8081/supervisor`

---

## EU GCP Cloud Run Deployment

- **Low-Cost Path A (Single EU Cloud Run Service in `europe-west1`):** [deploy/cloudbuild.path-a.yaml](deploy/cloudbuild.path-a.yaml)
- **Full 5-Service EU Production Topology:** [deploy/cloudbuild.yaml](deploy/cloudbuild.yaml) + [infra/terraform/main.tf](infra/terraform/main.tf)
- **Step-by-Step `gcloud` & Teardown Commands:** [deploy/COMMANDS.md](deploy/COMMANDS.md)

---

## Spec-Driven Development (SDD) Index

| Order | Document | Purpose |
| :--- | :--- | :--- |
| 1 | [01_requirements_spec.md](docs/01_requirements_spec.md) | Formal Requirements (`FR-*`, `NFR-*`), System Invariants (`INV-*`), Latency Budget, and BDD Acceptance Criteria |
| 2 | [02_high_level_design.md](docs/02_high_level_design.md) | High-Level Design, Dual-Corpus Hybrid RAG, Safe Action State Machine, and `3s` p95 Latency Design |
| 3 | [03_c4_architecture.md](docs/03_c4_architecture.md) | C4 Architecture Diagrams (Context, Containers, Components, Domain Code) |
| 4 | [04_gcp_reference_architecture.md](docs/04_gcp_reference_architecture.md) | EU-Only GCP Reference Architecture, Security Controls, Path A vs. Full Topology, and Cost Guardrails |
| 5 | [05_contracts_and_tool_specs.md](docs/05_contracts_and_tool_specs.md) | Contract-First Schemas: Domain Models, REST/SSE APIs, ADK `FunctionTool` Contracts, and Red-Team Eval Specs (`EVAL-*`) |
| 6 | [06_adr_001_adk_and_regional_gemini.md](docs/06_adr_001_adk_and_regional_gemini.md) | ADR-001: Google ADK + EU-Regional Gemini Flash/Pro Tiering + Context Caching |
| 7 | [07_adr_002_dual_corpus_and_safe_actions.md](docs/07_adr_002_dual_corpus_and_safe_actions.md) | ADR-002: Dual-Corpus Hybrid RAG (`pgvector` + `tsvector`), Cloud DLP, and Deterministic Policy Action Gateway |
| 8 | [08_implementation_plan.md](docs/08_implementation_plan.md) | Phased SDD Implementation Plan with Exit Criteria & Cost-Aware GCP Rollout |
