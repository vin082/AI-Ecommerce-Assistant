# ADR-001: Google ADK Orchestration & EU-Regional Gemini Model Tiering

- **Status:** Accepted
- **Date:** 2026-12-18
- **Traces To:** [01_requirements_spec.md](01_requirements_spec.md) (`INV-01`, `NFR-01`, `NFR-02`, `NFR-07`)

---

## 1. Context
The customer-support assistant must satisfy two tight constraints simultaneously:
1. **Strict EU Residency (`INV-01`):** Every Vertex AI Gemini and embedding call must remain in EU regions (`europe-west1` / `europe-west4`), prohibiting `global` endpoints.
2. **Sub-3s p95 Latency (`NFR-01`):** Conversational responses, RAG grounding, and read tool lookups must complete streaming within a 3-second p95 budget at retail scale (`< €0.015` per session).

---

## 2. Decision
1. **Agent Framework — Google ADK (`google-adk`):**
   - Use `LlmAgent` with typed `FunctionTool` definitions wrapped behind a thin `SupportAgentRuntime` boundary so core domain models and `PolicyEngine` remain framework-agnostic.
2. **Model Tiering — EU-Regional Gemini Flash Primary:**
   - **Hot Path (`support-agent`):** Regional GA **Gemini Flash** (e.g., `gemini-2.5-flash` in `europe-west1`) with SSE streaming and **Vertex AI Context Caching** for static store policies and tool schemas.
   - **Escalation / Offline Eval (`hitl-worker` / `evals`):** Regional **Gemini Pro** (e.g., `gemini-2.5-pro` in `europe-west1`) only for offline LLM-as-judge calibration or asynchronous supervisor case summaries—never on the synchronous 3s customer path.
3. **Startup Residency Guard:**
   - `config.check_eu_residency()` validates that `LOCATION` is in `{"europe-west1", "europe-west4", "europe-west3", "europe-west9", "eu"}` whenever `USE_MOCK_LLM=false`.

---

## 3. Alternatives Considered
| Option | Assessment |
| :--- | :--- |
| **Gemini Pro on every customer turn** | Rejected: higher TTFT and token cost jeopardize `< 3s` p95 and unit economics. |
| **Vertex AI `global` endpoint** | Rejected: violates EU-only GDPR data residency (`INV-01`). |
| **LangGraph + third-party LLM router** | Rejected: larger container CVE footprint and extra network hops outside GCP VPC-SC perimeter. |

---

## 4. Consequences
- **Positive:** Predictable `< 1.5s` p50 / `< 3.0s` p95 streaming latency, native Vertex AI IAM auth, and guaranteed EU regional execution.
- **Negative / Mitigation:** Certain preview Gemini models may only exist on `global` endpoints initially; standardizing on EU-regional GA Flash models avoids residency violations.
