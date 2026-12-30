"""EU-resident configuration and fail-fast residency enforcement (INV-01)."""

from __future__ import annotations

import os
from dotenv import load_dotenv

load_dotenv()

ALLOWED_EU_LOCATIONS = frozenset({
    "eu",
    "europe-west1",
    "europe-west3",
    "europe-west4",
    "europe-west8",
    "europe-west9",
    "europe-north1",
    "europe-central2",
    "europe-southwest1",
})

# GCP Project & EU Residency
PROJECT_ID = os.getenv("PROJECT_ID", "").strip()
LOCATION = os.getenv("LOCATION", "europe-west1").strip().lower()
REGION = os.getenv("REGION", "europe-west1").strip().lower()
LLM_LOCATION = os.getenv("LLM_LOCATION", LOCATION).strip().lower()
EMBEDDING_LOCATION = os.getenv("EMBEDDING_LOCATION", LOCATION).strip().lower()
ALLOW_GLOBAL_GEMINI_DEV_OVERRIDE = (
    os.getenv("ALLOW_GLOBAL_GEMINI_DEV_OVERRIDE", "false").strip().lower() == "true"
)
GCS_BUCKET_NAME = os.getenv("GCS_BUCKET_NAME", "").strip()
LOCAL_ARTIFACT_DIR = os.getenv("LOCAL_ARTIFACT_DIR", "./local_artifacts").strip()

# Database
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./ecom_local.db").strip()

# Vertex AI Models (EU regional GA models)
LLM_MODEL_NAME = os.getenv("LLM_MODEL_NAME", "gemini-3.8-flash").strip()
PRO_MODEL_NAME = os.getenv("PRO_MODEL_NAME", "gemini-2.5-pro").strip()
EMBEDDING_MODEL_NAME = os.getenv("EMBEDDING_MODEL_NAME", "text-embedding-005").strip()
GEMINI_THINKING_LEVEL = os.getenv("GEMINI_THINKING_LEVEL", "MINIMAL").strip().upper()
USE_MOCK_LLM = os.getenv("USE_MOCK_LLM", "true").strip().lower() == "true"
ENABLE_CONTEXT_CACHE = os.getenv("ENABLE_CONTEXT_CACHE", "true").strip().lower() == "true"

# Guardrails & DLP
GUARDRAIL_PROVIDER = os.getenv("GUARDRAIL_PROVIDER", "heuristic").strip().lower()
MODEL_ARMOR_LOCATION = os.getenv("MODEL_ARMOR_LOCATION", "europe-west4").strip().lower()
MODEL_ARMOR_TEMPLATE_ID = os.getenv("MODEL_ARMOR_TEMPLATE_ID", "ecom-support-guardrail").strip()
GUARDRAIL_FAIL_OPEN_INPUT = os.getenv("GUARDRAIL_FAIL_OPEN_INPUT", "false").strip().lower() == "true"
USE_CLOUD_DLP = os.getenv("USE_CLOUD_DLP", "false").strip().lower() == "true"
DLP_LOCATION = os.getenv("DLP_LOCATION", "europe-west1").strip().lower()

# Deterministic Policy Thresholds
AUTO_REFUND_LIMIT_EUR = float(os.getenv("AUTO_REFUND_LIMIT_EUR", "50.0"))
RETURN_WINDOW_DAYS = int(os.getenv("RETURN_WINDOW_DAYS", "30"))
REPEAT_REFUND_THRESHOLD_30D = int(os.getenv("REPEAT_REFUND_THRESHOLD_30D", "3"))
PROPOSAL_TTL_MINUTES = int(os.getenv("PROPOSAL_TTL_MINUTES", "15"))

# Retrieval & Latency Budgets
RETRIEVAL_TOP_K = int(os.getenv("RETRIEVAL_TOP_K", "5"))
MIN_RELEVANCE_SCORE = float(os.getenv("MIN_RELEVANCE_SCORE", "0.01"))

# Security & Auth
JWT_SECRET = os.getenv("JWT_SECRET", "dev-only-change-in-secret-manager").strip()
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256").strip()
CUSTOMER_TOKEN_TTL_HOURS = int(os.getenv("CUSTOMER_TOKEN_TTL_HOURS", "24"))
ADMIN_ACCESS_TOKEN = os.getenv("ADMIN_ACCESS_TOKEN", "").strip()
ADMIN_BYPASS_DEV_AUTH = os.getenv("ADMIN_BYPASS_DEV_AUTH", "true").strip().lower() == "true"
ALLOWED_STAFF_EMAILS = {
    e.strip().lower() for e in os.getenv("ALLOWED_STAFF_EMAILS", "").split(",") if e.strip()
}

# Google OAuth 2.0 / OIDC Sign-In Verification
REQUIRE_OAUTH_LOGIN = os.getenv("REQUIRE_OAUTH_LOGIN", "false").strip().lower() == "true"
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", "").strip()
OAUTH_ALLOWED_EMAILS = {
    e.strip().lower() for e in os.getenv("OAUTH_ALLOWED_EMAILS", "").split(",") if e.strip()
}

# Pub/Sub & Inter-Service URLs
PUBSUB_HITL_TOPIC = os.getenv("PUBSUB_HITL_TOPIC", "hitl-escalations").strip()
SUPPORT_AGENT_URL = os.getenv("SUPPORT_AGENT_URL", "").rstrip("/")
ORDERS_GATEWAY_URL = os.getenv("ORDERS_GATEWAY_URL", "").rstrip("/")
INGESTION_URL = os.getenv("INGESTION_URL", "").rstrip("/")
HITL_WORKER_URL = os.getenv("HITL_WORKER_URL", "").rstrip("/")
MCP_TOOLBOX_URL = os.getenv("MCP_TOOLBOX_URL", "").strip()

# ADK Session, Memory Bank & A2A Protocol
SESSION_BACKEND = os.getenv("SESSION_BACKEND", "memory").strip().lower()  # memory | database | vertex
MEMORY_BACKEND = os.getenv("MEMORY_BACKEND", "memory").strip().lower()    # memory | vertex
AGENT_ENGINE_ID = os.getenv("AGENT_ENGINE_ID", "").strip()
ENABLE_A2A_REMOTE = os.getenv("ENABLE_A2A_REMOTE", "false").strip().lower() == "true"

# GDPR Retention
PII_RETENTION_DAYS = int(os.getenv("PII_RETENTION_DAYS", "90"))


def check_eu_residency(
    *,
    location: str | None = None,
    region: str | None = None,
    dlp_location: str | None = None,
    llm_location: str | None = None,
    embedding_location: str | None = None,
    allow_global_override: bool | None = None,
    use_mock: bool | None = None,
    project_id: str | None = None,
) -> None:
    """Enforce INV-01: fail fast if any cloud endpoint/region is configured outside the EU."""
    loc = (location if location is not None else LOCATION).strip().lower()
    reg = (region if region is not None else REGION).strip().lower()
    dlp_loc = (dlp_location if dlp_location is not None else DLP_LOCATION).strip().lower()
    llm_loc = (llm_location if llm_location is not None else LLM_LOCATION).strip().lower()
    emb_loc = (embedding_location if embedding_location is not None else EMBEDDING_LOCATION).strip().lower()
    override = ALLOW_GLOBAL_GEMINI_DEV_OVERRIDE if allow_global_override is None else allow_global_override
    mock = USE_MOCK_LLM if use_mock is None else use_mock
    proj = (project_id if project_id is not None else PROJECT_ID).strip()

    for field_name, val in [
        ("LOCATION", loc),
        ("REGION", reg),
        ("DLP_LOCATION", dlp_loc),
        ("EMBEDDING_LOCATION", emb_loc),
    ]:
        if val not in ALLOWED_EU_LOCATIONS:
            raise ValueError(
                f"EU residency violation (INV-01): {field_name}='{val}' is not an approved EU location."
            )

    if llm_loc not in ALLOWED_EU_LOCATIONS:
        if not (override and llm_loc == "global"):
            raise ValueError(
                f"EU residency violation (INV-01): LLM_LOCATION='{llm_loc}' is not an approved EU location."
            )

    if not mock and not proj:
        raise ValueError("Missing required GCP configuration: PROJECT_ID must be set when USE_MOCK_LLM=false.")
