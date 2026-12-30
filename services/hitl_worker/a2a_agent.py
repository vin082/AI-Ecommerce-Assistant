"""A2A Agent wrapper for the Human-in-the-Loop (HITL) Escalation & Case Summary service."""

from __future__ import annotations

from typing import Any

from ecom_support.a2a import A2AServer, AgentCard, AgentSkill
from ecom_support.models import HitlReviewTask
from services.hitl_worker.worker import HitlSupervisorService


def build_hitl_a2a_server(hitl_service: HitlSupervisorService, base_url: str = "") -> A2AServer:
    """Build an A2AServer exposing HITL escalation registration and async Gemini Pro summarization."""
    card = AgentCard(
        name="eu-hitl-escalation-agent",
        description=(
            "Human-in-the-Loop escalation specialist that registers >€50/high-risk refunds "
            "and generates async EU-regional Gemini Pro risk briefs for human supervisors."
        ),
        url=base_url or "http://hitl-worker.internal/a2a",
        version="1.0.0",
        skills=[
            AgentSkill(
                id="register_escalation",
                name="Register HITL Escalation",
                description="Persists an escalated high-value or risk-flagged refund task for supervisor review.",
                tags=["hitl", "escalation", "governance"],
            ),
            AgentSkill(
                id="summarize_escalation",
                name="Summarize Escalation Case",
                description="Generates a concise PII-safe supervisor risk brief using EU Gemini Pro (ADR-001).",
                tags=["hitl", "summary", "gemini-pro"],
            ),
        ],
    )
    server = A2AServer(card)

    def _register(payload: dict[str, Any], _metadata: dict[str, Any]) -> dict[str, Any]:
        task = HitlReviewTask.model_validate(payload["task"] if "task" in payload else payload)
        saved = hitl_service.register_escalation(task)
        return {"task": saved.model_dump(mode="json")}

    async def _summarize(payload: dict[str, Any], _metadata: dict[str, Any]) -> dict[str, Any]:
        task_id = str(payload.get("task_id", "")).strip()
        return await hitl_service.summarize_escalation_case(task_id)

    server.register_skill("register_escalation", _register)
    server.register_skill("summarize_escalation", _summarize)
    return server
