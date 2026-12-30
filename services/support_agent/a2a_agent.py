"""A2A Agent wrapper exposing the CustomerSupportAgent multi-agent workflow via A2A."""

from __future__ import annotations

from typing import Any

from ecom_support.a2a import A2AServer, AgentCard, AgentSkill
from services.support_agent.agent import CustomerSupportAgent


def build_support_agent_a2a_server(agent: CustomerSupportAgent, base_url: str = "") -> A2AServer:
    """Build an A2AServer exposing `customer_support_turn` with standard Agent Card discovery."""
    card = AgentCard(
        name="eu-ecom-support-orchestrator",
        description=(
            "Multi-agent EU E-Commerce Customer Support orchestrator (ADK SequentialAgent + "
            "ParallelAgent) providing grounded policy Q&A, verified citations, and A2A action proposals."
        ),
        url=base_url or "http://support-agent.internal/a2a",
        version="2.0.0",
        skills=[
            AgentSkill(
                id="customer_support_turn",
                name="Customer Support Turn",
                description="Runs Guard -> Parallel(RAG, Orders A2A) -> Specialist -> Verify & Propose.",
                tags=["support", "rag", "adk", "multi-agent"],
            )
        ],
    )
    server = A2AServer(card)

    async def _run_turn(payload: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        cid = str(metadata.get("authenticated_customer_id") or "").strip()
        if not cid:
            raise PermissionError("Missing trusted authenticated_customer_id in A2A metadata (INV-02).")
        session_id = str(payload.get("session_id") or metadata.get("context_id") or "").strip()
        message = str(payload.get("message") or payload.get("text") or "").strip()

        tokens: list[str] = []
        citations: list[dict[str, Any]] = []
        proposal: dict[str, Any] | None = None
        done_payload: dict[str, Any] = {}

        async for ev in agent.stream_turn(session_id=session_id, customer_id=cid, raw_message=message):
            if ev["event"] == "token":
                tokens.append(ev["data"]["text"])
            elif ev["event"] == "citation":
                citations.append(ev["data"])
            elif ev["event"] == "action_proposal":
                proposal = ev["data"]
            elif ev["event"] == "done":
                done_payload = ev["data"]

        return {
            "reply_text": "".join(tokens),
            "citations": citations,
            "action_proposal": proposal,
            "done": done_payload,
        }

    server.register_skill("customer_support_turn", _run_turn)
    return server
