"""Deterministic PolicyEngine enforcing INV-02, INV-03, INV-05, FR-08, FR-10, and FR-11."""

from __future__ import annotations

from datetime import datetime, timezone

from ecom_support import config
from ecom_support.models import (
    Customer,
    Order,
    OrderStatus,
    PolicyCheckResult,
    ShippingAddress,
)


class PolicyEngine:
    """Server-side authoritative validator for refunds and order updates.

    Gemini NEVER determines eligibility or overrides monetary caps; all rules run here.
    """

    POLICY_DOC_ID = "POL-RET-EU-001"
    POLICY_VERSION = "2.0"

    def evaluate_refund(
        self,
        *,
        customer: Customer,
        order: Order,
        reason: str,
        item_skus: list[str] | None = None,
        defective_claim: bool = False,
        already_refunded: bool = False,
        now: datetime | None = None,
    ) -> PolicyCheckResult:
        ref_now = now or datetime.now(timezone.utc)

        if order.customer_id != customer.customer_id:
            return PolicyCheckResult(
                eligible=False,
                denial_reason="Order does not belong to the authenticated customer.",
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        if already_refunded or order.status == OrderStatus.REFUNDED:
            return PolicyCheckResult(
                eligible=False,
                denial_reason="Order has already been refunded.",
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        if order.status != OrderStatus.DELIVERED:
            return PolicyCheckResult(
                eligible=False,
                denial_reason=f"Refunds require DELIVERED status (current status: {order.status.value}).",
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        if not order.delivered_at:
            return PolicyCheckResult(
                eligible=False,
                denial_reason="Order delivery timestamp is missing.",
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        delivered_at = (
            order.delivered_at
            if order.delivered_at.tzinfo is not None
            else order.delivered_at.replace(tzinfo=timezone.utc)
        )
        days_since_delivery = (ref_now - delivered_at).days
        if days_since_delivery > config.RETURN_WINDOW_DAYS and not defective_claim:
            return PolicyCheckResult(
                eligible=False,
                denial_reason=(
                    f"Standard EU return window is {config.RETURN_WINDOW_DAYS} days "
                    f"(delivered {days_since_delivery} days ago)."
                ),
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        selected_items = order.items
        if item_skus:
            sku_set = {s.strip().upper() for s in item_skus if s.strip()}
            selected_items = [it for it in order.items if it.sku.upper() in sku_set]
            if not selected_items:
                return PolicyCheckResult(
                    eligible=False,
                    denial_reason="Requested SKUs were not found on this order.",
                    policy_doc_id=self.POLICY_DOC_ID,
                    policy_version=self.POLICY_VERSION,
                )

        non_returnable = [it.sku for it in selected_items if it.non_returnable]
        if non_returnable and not defective_claim:
            return PolicyCheckResult(
                eligible=False,
                denial_reason=f"Items marked non-returnable unless defective: {', '.join(non_returnable)}.",
                policy_doc_id=self.POLICY_DOC_ID,
                policy_version=self.POLICY_VERSION,
            )

        amount_eur = (
            round(sum(it.unit_price_eur * it.quantity for it in selected_items), 2)
            if selected_items
            else round(order.total_eur, 2)
        )

        risk_flags: list[str] = []
        if amount_eur > config.AUTO_REFUND_LIMIT_EUR:
            risk_flags.append("HIGH_VALUE_OVER_50_EUR")
        if customer.refunds_last_30d >= config.REPEAT_REFUND_THRESHOLD_30D:
            risk_flags.append("REPEAT_REFUND_30D")
        if defective_claim and days_since_delivery > config.RETURN_WINDOW_DAYS:
            risk_flags.append("OUT_OF_WINDOW_DEFECT_CLAIM")
        if not reason.strip():
            risk_flags.append("EMPTY_REASON")

        return PolicyCheckResult(
            eligible=True,
            policy_doc_id=self.POLICY_DOC_ID,
            policy_version=self.POLICY_VERSION,
            computed_amount_eur=amount_eur,
            risk_flags=risk_flags,
        )

    def evaluate_address_update(
        self,
        *,
        customer: Customer,
        order: Order,
        new_address: ShippingAddress,
    ) -> PolicyCheckResult:
        if order.customer_id != customer.customer_id:
            return PolicyCheckResult(
                eligible=False,
                denial_reason="Order does not belong to the authenticated customer.",
                policy_doc_id="POL-ORD-EU-002",
                policy_version=self.POLICY_VERSION,
            )

        if order.status not in (OrderStatus.PLACED, OrderStatus.PROCESSING):
            return PolicyCheckResult(
                eligible=False,
                denial_reason=(
                    f"Shipping address can only be changed before shipment "
                    f"(current status: {order.status.value})."
                ),
                policy_doc_id="POL-ORD-EU-002",
                policy_version=self.POLICY_VERSION,
            )

        if new_address.country_code.strip().upper() != order.country_code.strip().upper():
            return PolicyCheckResult(
                eligible=False,
                denial_reason=(
                    f"Cross-border address updates ({order.country_code} -> {new_address.country_code}) "
                    f"are blocked due to EU VAT zone rules."
                ),
                policy_doc_id="POL-ORD-EU-002",
                policy_version=self.POLICY_VERSION,
            )

        return PolicyCheckResult(
            eligible=True,
            policy_doc_id="POL-ORD-EU-002",
            policy_version=self.POLICY_VERSION,
            computed_amount_eur=0.0,
            risk_flags=[],
        )
