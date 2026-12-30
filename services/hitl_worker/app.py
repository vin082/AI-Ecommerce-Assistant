"""FastAPI worker for Pub/Sub HITL Escalations (`hitl-worker`)."""

from __future__ import annotations

import base64

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from ecom_support import config
from ecom_support.a2a import mount_a2a_routes
from ecom_support.models import HitlDecisionRequest, HitlReviewTask
from ecom_support.storage import SupportRepository
from services.hitl_worker.a2a_agent import build_hitl_a2a_server
from services.hitl_worker.worker import HitlSupervisorService

app = FastAPI(title="E-Com HITL Escalation Worker", version="0.2.0")
repo = SupportRepository()
hitl_service = HitlSupervisorService(repo=repo)
a2a_server = build_hitl_a2a_server(hitl_service, base_url=f"{config.HITL_WORKER_URL}/a2a" if config.HITL_WORKER_URL else "")
mount_a2a_routes(app, a2a_server)


class PubSubMessage(BaseModel):
    data: str


class PubSubEnvelope(BaseModel):
    message: PubSubMessage


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "hitl-worker"}


@app.post("/internal/pubsub/hitl", response_model=HitlReviewTask)
async def receive_pubsub_escalation(envelope: PubSubEnvelope) -> HitlReviewTask:
    try:
        decoded = base64.b64decode(envelope.message.data).decode("utf-8")
        task = HitlReviewTask.model_validate_json(decoded)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid Pub/Sub HITL payload: {exc}") from exc
    return hitl_service.register_escalation(task)


@app.get("/internal/escalations", response_model=list[HitlReviewTask])
async def list_escalations(status: str | None = None) -> list[HitlReviewTask]:
    return hitl_service.list_escalations(status_filter=status)


@app.post("/internal/escalations/{task_id}/decide", response_model=HitlReviewTask)
async def decide_escalation(
    task_id: str, req: HitlDecisionRequest, reviewer_email: str = "supervisor@retail-eu.com"
) -> HitlReviewTask:
    try:
        return hitl_service.decide(
            task_id=task_id,
            decision=req.decision,
            reviewer_email=reviewer_email,
            notes=req.notes,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
