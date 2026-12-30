"""FastAPI microservice for Google ADK Customer Support Agent (`support-agent`)."""

from __future__ import annotations

import json

from fastapi import FastAPI, Header
from fastapi.responses import StreamingResponse

from ecom_support import config
from ecom_support.a2a import mount_a2a_routes
from ecom_support.models import CustomerTurnRequest
from ecom_support.storage import SupportRepository
from services.support_agent.a2a_agent import build_support_agent_a2a_server
from services.support_agent.agent import CustomerSupportAgent

app = FastAPI(title="E-Com ADK Support Agent Service", version="0.2.0")
repo = SupportRepository()
agent = CustomerSupportAgent(repo=repo)
a2a_server = build_support_agent_a2a_server(agent, base_url=f"{config.SUPPORT_AGENT_URL}/a2a" if config.SUPPORT_AGENT_URL else "")
mount_a2a_routes(app, a2a_server)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "support-agent"}


@app.post("/internal/sessions/{session_id}/turns/stream")
async def stream_turn(
    session_id: str,
    req: CustomerTurnRequest,
    x_customer_id: str = Header(...),
) -> StreamingResponse:
    async def event_generator():
        try:
            async for item in agent.stream_turn(
                session_id=session_id,
                customer_id=x_customer_id,
                raw_message=req.message,
            ):
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
        except (KeyError, PermissionError, ValueError) as exc:
            yield f"event: error\ndata: {json.dumps({'detail': str(exc)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")
