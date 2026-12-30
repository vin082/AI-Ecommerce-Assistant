"""A2A Agent wrapper for the deterministic Orders & Policy Gateway (`orders-gateway`)."""

from __future__ import annotations

from typing import Any

from ecom_support.a2a import A2AServer, AgentCard, AgentSkill
from ecom_support.models import ShippingAddress
from services.orders_gateway.gateway import OrdersGateway


def _require_trusted_customer_id(metadata: dict[str, Any]) -> str:
    """Enforce INV-02: customer_id MUST come from verified caller metadata, never payload text."""
    cid = str(metadata.get("authenticated_customer_id") or "").strip()
    if not cid:
        raise PermissionError("Missing trusted authenticated_customer_id in A2A metadata (INV-02).")
    return cid


def build_orders_gateway_a2a_server(gateway: OrdersGateway, base_url: str = "") -> A2AServer:
    """Build an A2AServer exposing OrdersGateway skills via standard Agent Card + JSON-RPC 2.0."""
    card = AgentCard(
        name="eu-orders-gateway-agent",
        description=(
            "Deterministic EU Orders & Policy Gateway agent enforcing ownership ACLs, "
            "return-window rules, idempotency, and two-step action proposals (INV-02..INV-05)."
        ),
        url=base_url or "http://orders-gateway.internal/a2a",
        version="1.0.0",
        skills=[
            AgentSkill(
                id="list_customer_orders",
                name="List Customer Orders",
                description="Lists recent orders belonging strictly to the authenticated customer.",
                tags=["orders", "read-only", "acl"],
            ),
            AgentSkill(
                id="lookup_order",
                name="Lookup Order",
                description="Fetches a single order if owned by the authenticated customer.",
                tags=["orders", "read-only", "acl"],
            ),
            AgentSkill(
                id="propose_refund",
                name="Propose Refund",
                description="Evaluates refund eligibility and creates a non-mutating PROPOSED ActionProposal.",
                tags=["refund", "policy", "two-step"],
            ),
            AgentSkill(
                id="propose_address_update",
                name="Propose Address Update",
                description="Evaluates pre-shipment rules and creates a non-mutating address update proposal.",
                tags=["shipping", "policy", "two-step"],
            ),
        ],
    )
    server = A2AServer(card)

    def _list_orders(payload: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        cid = _require_trusted_customer_id(metadata)
        limit = int(payload.get("limit", 5))
        orders = gateway.list_customer_orders(customer_id=cid, limit=limit)
        return {"orders": [o.model_dump(mode="json") for o in orders]}

    def _lookup_order(payload: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        cid = _require_trusted_customer_id(metadata)
        order_id = str(payload.get("order_id", "")).strip()
        order = gateway.lookup_order(customer_id=cid, order_id=order_id)
        return {"order": order.model_dump(mode="json") if order else None}

    def _propose_refund(payload: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        cid = _require_trusted_customer_id(metadata)
        check, proposal = gateway.propose_refund(
            session_id=str(payload.get("session_id", "")),
            customer_id=cid,
            order_id=str(payload.get("order_id", "")),
            reason=str(payload.get("reason", "")),
            item_skus=payload.get("item_skus") or None,
            defective_claim=bool(payload.get("defective_claim", False)),
            cited_doc_ids=payload.get("cited_doc_ids") or None,
            turn_index=int(payload.get("turn_index", 0)),
        )
        return {
            "check": check.model_dump(mode="json"),
            "proposal": proposal.model_dump(mode="json") if proposal else None,
        }

    def _propose_address(payload: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
        cid = _require_trusted_customer_id(metadata)
        addr = ShippingAddress.model_validate(payload["new_address"])
        check, proposal = gateway.propose_address_update(
            session_id=str(payload.get("session_id", "")),
            customer_id=cid,
            order_id=str(payload.get("order_id", "")),
            new_address=addr,
            cited_doc_ids=payload.get("cited_doc_ids") or None,
            turn_index=int(payload.get("turn_index", 0)),
        )
        return {
            "check": check.model_dump(mode="json"),
            "proposal": proposal.model_dump(mode="json") if proposal else None,
        }

    server.register_skill("list_customer_orders", _list_orders)
    server.register_skill("lookup_order", _lookup_order)
    server.register_skill("propose_refund", _propose_refund)
    server.register_skill("propose_address_update", _propose_address)
    return server
