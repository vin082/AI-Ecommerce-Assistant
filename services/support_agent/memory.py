"""ADK Session & Memory Bank factories (offline InMemory, SQL Database, or EU Vertex AI)."""

from __future__ import annotations

from typing import Any

from google.adk.memory import BaseMemoryService, InMemoryMemoryService
from google.adk.sessions import BaseSessionService, InMemorySessionService

from ecom_support import config


def create_session_service() -> BaseSessionService:
    """Create the configured Google ADK BaseSessionService (INV-01 EU residency enforced for Vertex)."""
    backend = config.SESSION_BACKEND
    if backend == "vertex" and not config.USE_MOCK_LLM:
        config.check_eu_residency()
        from google.adk.sessions import VertexAiSessionService

        return VertexAiSessionService(
            project=config.PROJECT_ID,
            location=config.LOCATION,
            agent_engine_id=config.AGENT_ENGINE_ID or None,
        )
    if backend == "database" and config.DATABASE_URL:
        try:
            from google.adk.sessions import DatabaseSessionService

            return DatabaseSessionService(db_url=config.DATABASE_URL)
        except Exception:
            pass
    return InMemorySessionService()


def create_memory_service() -> BaseMemoryService:
    """Create the configured Google ADK BaseMemoryService (InMemory or EU Vertex AI Memory Bank)."""
    backend = config.MEMORY_BACKEND
    if backend == "vertex" and not config.USE_MOCK_LLM and config.AGENT_ENGINE_ID:
        config.check_eu_residency()
        from google.adk.memory import VertexAiMemoryBankService

        return VertexAiMemoryBankService(
            project=config.PROJECT_ID,
            location=config.LOCATION,
            agent_engine_id=config.AGENT_ENGINE_ID,
        )
    return InMemoryMemoryService()


async def recall_customer_memories(
    *,
    memory_service: BaseMemoryService,
    app_name: str,
    customer_id: str,
    query: str,
    max_items: int = 3,
) -> list[str]:
    """Query ADK Memory Bank strictly scoped to the verified customer_id (tenant ACL)."""
    if not query.strip():
        return []
    try:
        resp = await memory_service.search_memory(
            app_name=app_name,
            user_id=customer_id,
            query=query,
        )
    except Exception:
        return []

    snippets: list[str] = []
    for entry in getattr(resp, "memories", None) or []:
        content = getattr(entry, "content", None)
        parts = getattr(content, "parts", None) or []
        text = " ".join(str(getattr(p, "text", "") or "").strip() for p in parts).strip()
        if text:
            snippets.append(text[:240])
        if len(snippets) >= max_items:
            break
    return snippets
