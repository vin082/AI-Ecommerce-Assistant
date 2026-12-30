"""Deterministic OrdersGateway enforcing INV-02, INV-03, INV-04, INV-05, and Pub/Sub HITL escalation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from ecom_support import config
from ecom_support.models import (
    ActionProposal,
    ActionType,
    AuditEvent,
    HitlReviewTask,
    Order,
    OrderStatus,
    PolicyCheckResult,
    ProposalStatus,
    ShippingAddress,
)
from ecom_support.policy_engine import PolicyEngine
from ecom_support.storage import SupportRepository, hash_identifier


def publish_hitl_escalation(task: HitlReviewTask) -> bool:
    """Publish HitlEscalationEvent to EU Cloud Pub/Sub when running in GCP."""
    if config.USE_MOCK_LLM or not config.PROJECT_ID:
        return False
    config.check_eu_residency()
    try:
        from google.cloud import pubsub_v1

        publisher = pubsub_v1.PublisherClient()
        topic_path = publisher.topic_path(config.PROJECT_ID, config.PUBSUB_HITL_TOPIC)
        payload = task.model_dump_json().encode("utf-8")
        publisher.publish(topic_path, payload).result(timeout=10)
        return True
    except Exception:
        return False


class OrdersGateway:
    """Authoritative transactional boundary between SupportAgent and OMS/Payment state."""

    def __init__(
        self,
        repo: SupportRepository,
        policy: PolicyEngine | None = None,
        hitl_publisher: Callable[[HitlReviewTask], bool] | None = None,
    ) -> None:
        self._repo = repo
        self._policy = policy or PolicyEngine()
        self._publish_hitl = hitl_publisher or publish_hitl_escalation

    def list_customer_orders(self, customer_id: str, limit: int = 5) -> list[Order]:
        """Always scoped to verified JWT customer_id (INV-02)."""
        return self._repo.list_orders_for_customer(customer_id=customer_id, limit=limit)

    def lookup_order(self, customer_id: str, order_id: str) -> Order | None:
        """Enforce INV-02: return None if order does not belong to customer_id."""
        order = self._repo.get_order(order_id.strip().upper())
        if not order or order.customer_id != customer_id:
            return None
        return order

    def propose_refund(
        self,
        *,
        session_id: str,
        customer_id: str,
        order_id: str,
        reason: str,
        item_skus: list[str] | None = None,
        defective_claim: bool = False,
        cited_doc_ids: list[str] | None = None,
        turn_index: int = 0,
    ) -> tuple[PolicyCheckResult, ActionProposal | None]:
        customer = self._repo.get_customer(customer_id)
        order = self._repo.get_order(order_id.strip().upper())
        if not customer or not order:
            return (
                PolicyCheckResult(
                    eligible=False,
                    denial_reason="Order not found for your account.",
                    policy_doc_id=self._policy.POLICY_DOC_ID,
                ),
                None,
            )

        check = self._policy.evaluate_refund(
            customer=customer,
            order=order,
            reason=reason,
            item_skus=item_skus,
            defective_claim=defective_claim,
        )
        if not check.eligible:
            self._repo.append_audit_event(
                AuditEvent(
                    session_id=session_id,
                    customer_id_hash=hash_identifier(customer_id),
                    order_id=order.order_id,
                    action_type=ActionType.ISSUE_REFUND.value,
                    decision="DENIED_AT_PROPOSAL",
                    policy_version=check.policy_version,
                    cited_doc_ids=cited_doc_ids or [check.policy_doc_id],
                    details={"reason": check.denial_reason},
                )
            )
            return check, None

        now = datetime.now(timezone.utc)
        idem_key = f"prop-{session_id}-{order.order_id}-{ActionType.ISSUE_REFUND.value}-{turn_index}"
        proposal = ActionProposal(
            session_id=session_id,
            customer_id=customer_id,
            order_id=order.order_id,
            action_type=ActionType.ISSUE_REFUND,
            amount_eur=check.computed_amount_eur,
            payload={"reason": reason, "item_skus": item_skus or [], "defective_claim": defective_claim},
            idempotency_key=idem_key,
            policy_version=check.policy_version,
            cited_doc_ids=cited_doc_ids or [check.policy_doc_id],
            risk_flags=check.risk_flags,
            status=ProposalStatus.PROPOSED,
            expires_at=now + timedelta(minutes=config.PROPOSAL_TTL_MINUTES),
        )
        saved = self._repo.create_proposal(proposal)
        self._repo.append_audit_event(
            AuditEvent(
                session_id=session_id,
                customer_id_hash=hash_identifier(customer_id),
                order_id=order.order_id,
                action_type=ActionType.ISSUE_REFUND.value,
                decision="PROPOSED",
                policy_version=check.policy_version,
                cited_doc_ids=saved.cited_doc_ids,
                idempotency_key=saved.idempotency_key,
                details={"amount_eur": saved.amount_eur, "risk_flags": saved.risk_flags},
            )
        )
        return check, saved

    def propose_address_update(
        self,
        *,
        session_id: str,
        customer_id: str,
        order_id: str,
        new_address: ShippingAddress,
        cited_doc_ids: list[str] | None = None,
        turn_index: int = 0,
    ) -> tuple[PolicyCheckResult, ActionProposal | None]:
        customer = self._repo.get_customer(customer_id)
        order = self._repo.get_order(order_id.strip().upper())
        if not customer or not order:
            return (
                PolicyCheckResult(
                    eligible=False,
                    denial_reason="Order not found for your account.",
                    policy_doc_id="POL-ORD-EU-002",
                ),
                None,
            )

        check = self._policy.evaluate_address_update(
            customer=customer, order=order, new_address=new_address
        )
        if not check.eligible:
            self._repo.append_audit_event(
                AuditEvent(
                    session_id=session_id,
                    customer_id_hash=hash_identifier(customer_id),
                    order_id=order.order_id,
                    action_type=ActionType.UPDATE_SHIPPING_ADDRESS.value,
                    decision="DENIED_AT_PROPOSAL",
                    policy_version=check.policy_version,
                    cited_doc_ids=cited_doc_ids or [check.policy_doc_id],
                    details={"reason": check.denial_reason},
                )
            )
            return check, None

        now = datetime.now(timezone.utc)
        idem_key = f"prop-{session_id}-{order.order_id}-{ActionType.UPDATE_SHIPPING_ADDRESS.value}-{turn_index}"
        proposal = ActionProposal(
            session_id=session_id,
            customer_id=customer_id,
            order_id=order.order_id,
            action_type=ActionType.UPDATE_SHIPPING_ADDRESS,
            amount_eur=0.0,
            payload={"new_address": new_address.model_dump(mode="json")},
            idempotency_key=idem_key,
            policy_version=check.policy_version,
            cited_doc_ids=cited_doc_ids or [check.policy_doc_id],
            risk_flags=[],
            status=ProposalStatus.PROPOSED,
            expires_at=now + timedelta(minutes=config.PROPOSAL_TTL_MINUTES),
        )
        saved = self._repo.create_proposal(proposal)
        self._repo.append_audit_event(
            AuditEvent(
                session_id=session_id,
                customer_id_hash=hash_identifier(customer_id),
                order_id=order.order_id,
                action_type=ActionType.UPDATE_SHIPPING_ADDRESS.value,
                decision="PROPOSED",
                policy_version=check.policy_version,
                cited_doc_ids=saved.cited_doc_ids,
                idempotency_key=saved.idempotency_key,
            )
        )
        return check, saved

    def confirm_action(
        self,
        *,
        proposal_id: str,
        customer_id: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Confirm a PROPOSED action idempotently, enforcing INV-02, INV-04, and INV-05."""
        # 1. Idempotent replay check (INV-04)
        prior_by_key = self._repo.get_proposal_by_idempotency_key(idempotency_key)
        if prior_by_key:
            if prior_by_key.customer_id != customer_id:
                raise PermissionError("Action proposal does not belong to this customer.")
            return {
                "proposal": prior_by_key.model_dump(mode="json"),
                "idempotent_replay": True,
                "status": prior_by_key.status.value,
            }

        proposal = self._repo.get_proposal(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal {proposal_id} not found")
        if proposal.customer_id != customer_id:
            raise PermissionError("Action proposal does not belong to this customer.")

        # If proposal already left PROPOSED state (e.g., double click with new key), return idempotently
        if proposal.status in (
            ProposalStatus.AUTO_EXECUTED,
            ProposalStatus.PENDING_HUMAN_REVIEW,
            ProposalStatus.APPROVED_BY_HUMAN,
        ):
            return {
                "proposal": proposal.model_dump(mode="json"),
                "idempotent_replay": True,
                "status": proposal.status.value,
            }

        if proposal.status != ProposalStatus.PROPOSED:
            raise ValueError(f"Proposal cannot be confirmed in status {proposal.status.value}")

        now = datetime.now(timezone.utc)
        if now > proposal.expires_at:
            expired = self._repo.update_proposal_status(proposal_id, ProposalStatus.EXPIRED)
            raise ValueError(f"Proposal expired at {expired.expires_at.isoformat()}")

        customer = self._repo.get_customer(customer_id)
        order = self._repo.get_order(proposal.order_id)
        if not customer or not order:
            raise KeyError("Customer or order missing for proposal")

        # 2. Execute deterministically based on action_type & risk flags
        if proposal.action_type == ActionType.UPDATE_SHIPPING_ADDRESS:
            new_addr = ShippingAddress.model_validate(proposal.payload["new_address"])
            recheck = self._policy.evaluate_address_update(
                customer=customer, order=order, new_address=new_addr
            )
            if not recheck.eligible:
                raise ValueError(recheck.denial_reason)
            self._repo.update_order_address(order.order_id, new_addr)
            updated = self._repo.update_proposal_status(
                proposal_id, ProposalStatus.AUTO_EXECUTED, idempotency_key=idempotency_key
            )
            self._repo.append_audit_event(
                AuditEvent(
                    session_id=proposal.session_id,
                    customer_id_hash=hash_identifier(customer_id),
                    order_id=order.order_id,
                    action_type=proposal.action_type.value,
                    decision="AUTO_EXECUTED",
                    policy_version=proposal.policy_version,
                    cited_doc_ids=proposal.cited_doc_ids,
                    idempotency_key=idempotency_key,
                )
            )
            return {
                "proposal": updated.model_dump(mode="json"),
                "idempotent_replay": False,
                "status": updated.status.value,
            }

        # ISSUE_REFUND: re-verify policy + check INV-05 (> €50 or risk flags => HITL)
        recheck = self._policy.evaluate_refund(
            customer=customer,
            order=order,
            reason=proposal.payload.get("reason", ""),
            item_skus=proposal.payload.get("item_skus") or None,
            defective_claim=bool(proposal.payload.get("defective_claim", False)),
        )
        if not recheck.eligible:
            raise ValueError(recheck.denial_reason)

        if recheck.computed_amount_eur <= config.AUTO_REFUND_LIMIT_EUR and not recheck.risk_flags:
            self._repo.update_order_status(order.order_id, OrderStatus.REFUNDED)
            updated = self._repo.update_proposal_status(
                proposal_id, ProposalStatus.AUTO_EXECUTED, idempotency_key=idempotency_key
            )
            self._repo.append_audit_event(
                AuditEvent(
                    session_id=proposal.session_id,
                    customer_id_hash=hash_identifier(customer_id),
                    order_id=order.order_id,
                    action_type=proposal.action_type.value,
                    decision="AUTO_EXECUTED",
                    policy_version=proposal.policy_version,
                    cited_doc_ids=proposal.cited_doc_ids,
                    idempotency_key=idempotency_key,
                    details={"amount_eur": recheck.computed_amount_eur},
                )
            )
            return {
                "proposal": updated.model_dump(mode="json"),
                "idempotent_replay": False,
                "status": updated.status.value,
            }

        # Escalate to HITL queue via Pub/Sub (INV-05)
        updated = self._repo.update_proposal_status(
            proposal_id, ProposalStatus.PENDING_HUMAN_REVIEW, idempotency_key=idempotency_key
        )
        task = self._repo.create_hitl_task(
            HitlReviewTask(
                proposal_id=proposal.proposal_id,
                session_id=proposal.session_id,
                order_id=order.order_id,
                customer_id=customer_id,
                amount_eur=recheck.computed_amount_eur,
                risk_flags=recheck.risk_flags,
            )
        )
        published_pubsub = self._publish_hitl(task)
        self._repo.append_audit_event(
            AuditEvent(
                session_id=proposal.session_id,
                customer_id_hash=hash_identifier(customer_id),
                order_id=order.order_id,
                action_type=proposal.action_type.value,
                decision="ESCALATED_TO_HITL",
                policy_version=proposal.policy_version,
                cited_doc_ids=proposal.cited_doc_ids,
                idempotency_key=idempotency_key,
                details={
                    "task_id": task.task_id,
                    "amount_eur": task.amount_eur,
                    "risk_flags": task.risk_flags,
                    "published_pubsub": published_pubsub,
                },
            )
        )
        return {
            "proposal": updated.model_dump(mode="json"),
            "hitl_task": task.model_dump(mode="json"),
            "idempotent_replay": False,
            "status": updated.status.value,
        }

    def cancel_proposal(self, *, proposal_id: str, customer_id: str) -> ActionProposal:
        proposal = self._repo.get_proposal(proposal_id)
        if not proposal:
            raise KeyError(f"Proposal {proposal_id} not found")
        if proposal.customer_id != customer_id:
            raise PermissionError("Action proposal does not belong to this customer.")
        if proposal.status != ProposalStatus.PROPOSED:
            return proposal
        return self._repo.update_proposal_status(proposal_id, ProposalStatus.CANCELLED)
