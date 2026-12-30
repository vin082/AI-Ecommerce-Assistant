"""FastAPI microservice for Orders & Refunds Gateway (`orders-gateway`)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from ecom_support import config
from ecom_support.a2a import mount_a2a_routes
from ecom_support.models import ConfirmActionRequest, Order, ShippingAddress
from ecom_support.storage import SupportRepository
from services.orders_gateway.a2a_agent import build_orders_gateway_a2a_server
from services.orders_gateway.gateway import OrdersGateway

app = FastAPI(title="E-Com Orders & Policy Gateway", version="0.2.0")
repo = SupportRepository()
gateway = OrdersGateway(repo=repo)
a2a_server = build_orders_gateway_a2a_server(gateway, base_url=f"{config.ORDERS_GATEWAY_URL}/a2a" if config.ORDERS_GATEWAY_URL else "")
mount_a2a_routes(app, a2a_server)


class ProposeRefundBody(BaseModel):
    session_id: str
    order_id: str
    reason: str
    item_skus: list[str] = []
    defective_claim: bool = False
    cited_doc_ids: list[str] = []
    turn_index: int = 0


class ProposeAddressBody(BaseModel):
    session_id: str
    order_id: str
    new_address: ShippingAddress
    cited_doc_ids: list[str] = []
    turn_index: int = 0


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "orders-gateway"}


@app.get("/internal/orders", response_model=list[Order])
async def list_orders(x_customer_id: str = Header(...)) -> list[Order]:
    return gateway.list_customer_orders(customer_id=x_customer_id)


@app.get("/internal/orders/{order_id}", response_model=Order)
async def get_order(order_id: str, x_customer_id: str = Header(...)) -> Order:
    order = gateway.lookup_order(customer_id=x_customer_id, order_id=order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    return order


@app.post("/internal/proposals/refund")
async def propose_refund(body: ProposeRefundBody, x_customer_id: str = Header(...)) -> dict[str, Any]:
    check, proposal = gateway.propose_refund(
        session_id=body.session_id,
        customer_id=x_customer_id,
        order_id=body.order_id,
        reason=body.reason,
        item_skus=body.item_skus or None,
        defective_claim=body.defective_claim,
        cited_doc_ids=body.cited_doc_ids or None,
        turn_index=body.turn_index,
    )
    return {
        "check": check.model_dump(mode="json"),
        "proposal": proposal.model_dump(mode="json") if proposal else None,
    }


@app.post("/internal/proposals/address")
async def propose_address(body: ProposeAddressBody, x_customer_id: str = Header(...)) -> dict[str, Any]:
    check, proposal = gateway.propose_address_update(
        session_id=body.session_id,
        customer_id=x_customer_id,
        order_id=body.order_id,
        new_address=body.new_address,
        cited_doc_ids=body.cited_doc_ids or None,
        turn_index=body.turn_index,
    )
    return {
        "check": check.model_dump(mode="json"),
        "proposal": proposal.model_dump(mode="json") if proposal else None,
    }


@app.post("/internal/actions/{proposal_id}/confirm")
async def confirm_action(
    proposal_id: str, body: ConfirmActionRequest, x_customer_id: str = Header(...)
) -> dict[str, Any]:
    try:
        return gateway.confirm_action(
            proposal_id=proposal_id,
            customer_id=x_customer_id,
            idempotency_key=body.idempotency_key,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
