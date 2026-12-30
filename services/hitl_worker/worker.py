"""Human-in-the-Loop (HITL) escalation queue handler, supervisor decisions, and async Gemini Pro summarizer."""

from __future__ import annotations

from ecom_support import config
from ecom_support.llm import LLMClient, get_llm_client
from ecom_support.models import (
    AuditEvent,
    HitlReviewTask,
    OrderStatus,
    ProposalStatus,
)
from ecom_support.storage import SupportRepository, hash_identifier


class HitlSupervisorService:
    """Manages escalated > €50 or risk-flagged refund approvals and async case summaries (ADR-001)."""

    def __init__(self, repo: SupportRepository, llm: LLMClient | None = None) -> None:
        self._repo = repo
        self._llm = llm

    def register_escalation(self, task: HitlReviewTask) -> HitlReviewTask:
        return self._repo.create_hitl_task(task)

    def list_escalations(self, status_filter: str | None = None) -> list[HitlReviewTask]:
        return self._repo.list_hitl_tasks(status_filter=status_filter)

    async def summarize_escalation_case(self, task_id: str) -> dict[str, object]:
        """Generate an async supervisor brief using EU-regional Gemini Pro (offline deterministic in mock mode)."""
        tasks = self._repo.list_hitl_tasks()
        task = next((t for t in tasks if t.task_id == task_id), None)
        if task is None:
            raise KeyError(f"HITL task {task_id} not found")

        sess = self._repo.get_session(task.session_id) or {"turns": []}
        order = self._repo.get_order(task.order_id)
        turns_text = "\n".join(
            f"{t.speaker.upper()}: {t.message_text}" for t in (sess.get("turns") or [])[-6:]
        )

        if config.USE_MOCK_LLM:
            flags_str = ", ".join(task.risk_flags) if task.risk_flags else "none"
            order_status = order.status.value if order else "UNKNOWN"
            recommendation = "REVIEW_EVIDENCE" if task.risk_flags else "APPROVE_IF_VALID"
            summary = (
                f"Order {task.order_id} (€{task.amount_eur:.2f}, status={order_status}) escalated "
                f"with risk flags [{flags_str}]. Customer transcript reviewed; verify defect/policy "
                f"compliance before final settlement."
            )
            return {
                "task_id": task.task_id,
                "order_id": task.order_id,
                "amount_eur": task.amount_eur,
                "risk_flags": task.risk_flags,
                "recommendation": recommendation,
                "summary": summary,
                "model_used": "mock-pro-summarizer",
            }

        llm = self._llm or get_llm_client()
        prompt = (
            f"TASK_ID: {task.task_id}\n"
            f"ORDER_ID: {task.order_id}\n"
            f"AMOUNT_EUR: {task.amount_eur}\n"
            f"RISK_FLAGS: {task.risk_flags}\n"
            f"RECENT_TRANSCRIPT:\n{turns_text}"
        )
        system_prompt = (
            "You are an EU retail risk analyst summarizing a high-value refund escalation "
            "for a human supervisor. Be concise (3 sentences max), factual, and PII-safe."
        )
        chunks = [
            chunk
            async for chunk in llm.stream_text(
                prompt=prompt,
                system_prompt=system_prompt,
                model_name=config.PRO_MODEL_NAME,
            )
        ]
        return {
            "task_id": task.task_id,
            "order_id": task.order_id,
            "amount_eur": task.amount_eur,
            "risk_flags": task.risk_flags,
            "recommendation": "REVIEW_EVIDENCE" if task.risk_flags else "APPROVE_IF_VALID",
            "summary": "".join(chunks).strip(),
            "model_used": config.PRO_MODEL_NAME,
        }

    def decide(
        self,
        *,
        task_id: str,
        decision: str,
        reviewer_email: str,
        notes: str = "",
    ) -> HitlReviewTask:
        approved = decision.strip().upper() == "APPROVE"
        updated_task = self._repo.decide_hitl_task(
            task_id=task_id,
            approved=approved,
            reviewer_email=reviewer_email,
            notes=notes,
        )
        new_prop_status = (
            ProposalStatus.APPROVED_BY_HUMAN if approved else ProposalStatus.REJECTED_BY_HUMAN
        )
        self._repo.update_proposal_status(updated_task.proposal_id, new_prop_status)
        if approved:
            self._repo.update_order_status(updated_task.order_id, OrderStatus.REFUNDED)

        self._repo.append_audit_event(
            AuditEvent(
                session_id=updated_task.session_id,
                customer_id_hash=hash_identifier(updated_task.customer_id),
                order_id=updated_task.order_id,
                action_type="HITL_REFUND_DECISION",
                decision=updated_task.status,
                details={
                    "task_id": updated_task.task_id,
                    "reviewer_email": reviewer_email,
                    "notes": notes,
                    "amount_eur": updated_task.amount_eur,
                },
            )
        )
        return updated_task
