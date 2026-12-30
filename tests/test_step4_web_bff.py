"""Step 4 end-to-end tests for Web BFF, scoped JWTs, SSE, HITL console, & GDPR erasure."""

from __future__ import annotations

import base64
import json
import os
import tempfile

os.environ["USE_MOCK_LLM"] = "true"
os.environ["ADMIN_BYPASS_DEV_AUTH"] = "true"

from fastapi.testclient import TestClient

from ecom_support import config as cfg
from ecom_support.models import HitlReviewTask
from ecom_support.storage import ArtifactStore, SupportRepository
from services.hitl_worker.worker import HitlSupervisorService
from services.ingestion.pipeline import KnowledgeIngestionPipeline
from services.ingestion.seed_data import seed_demo_environment
from services.orders_gateway.gateway import OrdersGateway
from services.support_agent.agent import CustomerSupportAgent
from services.web_bff import app as bff_module


def test_web_bff_end_to_end_customer_and_supervisor_flows() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        test_repo = SupportRepository(database_url=f"sqlite:///{tmp}/bff.db")
        test_art = ArtifactStore(bucket_name="", local_dir=f"{tmp}/art")
        prev_repo, prev_art = bff_module.repo, bff_module.artifacts
        prev_pipe, prev_gw, prev_agent, prev_hitl = (
            bff_module.local_pipeline,
            bff_module.local_gateway,
            bff_module.local_agent,
            bff_module.local_hitl,
        )
        published: list[HitlReviewTask] = []
        try:
            bff_module.repo = test_repo
            bff_module.artifacts = test_art
            bff_module.local_pipeline = KnowledgeIngestionPipeline(repo=test_repo, artifacts=test_art)
            bff_module.local_gateway = OrdersGateway(
                repo=test_repo, hitl_publisher=lambda t: (published.append(t) or True)
            )
            bff_module.local_agent = CustomerSupportAgent(repo=test_repo, gateway=bff_module.local_gateway)
            bff_module.local_hitl = HitlSupervisorService(repo=test_repo)
            seed_demo_environment(test_repo, bff_module.local_pipeline)

            client = TestClient(bff_module.app)

            # 1. Start scoped session for Anna Weber (cust-de-101)
            sess_resp = client.post("/api/v1/customer/sessions", json={"customer_id": "cust-de-101"})
            assert sess_resp.status_code == 200
            sess_data = sess_resp.json()
            sid = sess_data["session_id"]
            token = sess_data["customer_token"]

            # 2. Scoped JWT prevents accessing a different session_id
            assert (
                client.get(
                    "/api/v1/customer/sessions/other-session-id",
                    headers={"Authorization": f"Bearer {token}"},
                ).status_code
                == 403
            )

            # 3. Grounded Q&A over SSE
            qa_resp = client.post(
                f"/api/v1/customer/sessions/{sid}/turns",
                headers={"Authorization": f"Bearer {token}"},
                json={"message": "How does Error E42 work on SKU-BLEND-900?"},
            )
            assert qa_resp.status_code == 200
            assert "event: citation" in qa_resp.text
            assert "MAN-BLEND-900" in qa_resp.text

            # 4. Propose > €50 refund on ORD-1002 & confirm -> escalates to HITL
            prop_resp = client.post(
                f"/api/v1/customer/sessions/{sid}/turns",
                headers={"Authorization": f"Bearer {token}"},
                json={"message": "Please refund ORD-1002 because of Error E42 burnt smell."},
            )
            assert "event: action_proposal" in prop_resp.text
            prop_line = [
                ln.replace("data:", "").strip()
                for ln in prop_resp.text.splitlines()
                if ln.startswith("data:") and "proposal_id" in ln
            ][0]
            proposal = json.loads(prop_line)

            conf_resp = client.post(
                f"/api/v1/customer/actions/{proposal['proposal_id']}/confirm",
                headers={"Authorization": f"Bearer {token}"},
                json={"idempotency_key": "bff-confirm-ord1002"},
            )
            assert conf_resp.status_code == 200
            assert conf_resp.json()["status"] == "PENDING_HUMAN_REVIEW"
            assert len(published) == 1

            # 5. Supervisor reviews and approves escalation
            sup_list = client.get("/api/v1/supervisor/escalations").json()
            assert len(sup_list["escalations"]) == 1
            task_id = sup_list["escalations"][0]["task_id"]

            dec = client.post(
                f"/api/v1/supervisor/escalations/{task_id}/decide",
                json={"decision": "APPROVE", "notes": "Defect confirmed"},
            )
            assert dec.status_code == 200
            assert dec.json()["task"]["status"] == "APPROVED_BY_HUMAN"

            # 6. GDPR customer erasure removes sessions while keeping anonymized audit trail
            erase = client.post("/api/v1/admin/customers/cust-de-101/erase")
            assert erase.status_code == 200
            assert erase.json()["deleted_sessions"] == 1
            assert len(test_repo.list_audit_events(order_id="ORD-1002")) >= 2
        finally:
            test_repo.close()
            bff_module.repo, bff_module.artifacts = prev_repo, prev_art
            bff_module.local_pipeline, bff_module.local_gateway, bff_module.local_agent, bff_module.local_hitl = (
                prev_pipe,
                prev_gw,
                prev_agent,
                prev_hitl,
            )


def test_supervisor_auth_gate_with_secret_token() -> None:
    prev_tok, prev_bypass = cfg.ADMIN_ACCESS_TOKEN, cfg.ADMIN_BYPASS_DEV_AUTH
    with tempfile.TemporaryDirectory() as tmp:
        test_repo = SupportRepository(database_url=f"sqlite:///{tmp}/auth.db")
        test_art = ArtifactStore(bucket_name="", local_dir=f"{tmp}/art")
        prev_repo, prev_pipe = bff_module.repo, bff_module.local_pipeline
        try:
            bff_module.repo = test_repo
            bff_module.local_pipeline = KnowledgeIngestionPipeline(repo=test_repo, artifacts=test_art)
            cfg.ADMIN_ACCESS_TOKEN = "eu-supervisor-secret"
            cfg.ADMIN_BYPASS_DEV_AUTH = False

            client = TestClient(bff_module.app)
            assert client.get("/supervisor").status_code == 401
            assert client.get("/api/v1/supervisor/escalations").status_code == 401

            basic = base64.b64encode(b"sup@retail-eu.com:eu-supervisor-secret").decode("ascii")
            assert client.get("/supervisor", headers={"Authorization": f"Basic {basic}"}).status_code == 200
        finally:
            test_repo.close()
            bff_module.repo, bff_module.local_pipeline = prev_repo, prev_pipe
            cfg.ADMIN_ACCESS_TOKEN = prev_tok
            cfg.ADMIN_BYPASS_DEV_AUTH = prev_bypass


def test_ensure_demo_seeded_repairs_partial_db_without_duplicating_chunks() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        test_repo = SupportRepository(database_url=f"sqlite:///{tmp}/partial.db")
        test_art = ArtifactStore(bucket_name="", local_dir=f"{tmp}/art")
        prev_repo, prev_pipe = bff_module.repo, bff_module.local_pipeline
        try:
            bff_module.repo = test_repo
            bff_module.local_pipeline = KnowledgeIngestionPipeline(repo=test_repo, artifacts=test_art)
            seed_demo_environment(test_repo, bff_module.local_pipeline)
            initial_chunks = len(test_repo.query_active_chunks(country_code="DE"))

            # Simulate partial DB state: chunks exist, customer missing
            from sqlalchemy import delete
            from ecom_support.storage import CustomerORM, OrderORM

            with test_repo.SessionLocal() as db:
                db.execute(delete(OrderORM))
                db.execute(delete(CustomerORM))
                db.commit()
            assert test_repo.get_customer("cust-de-101") is None

            bff_module.ensure_demo_seeded()
            assert test_repo.get_customer("cust-de-101") is not None
            assert len(test_repo.query_active_chunks(country_code="DE")) == initial_chunks
        finally:
            test_repo.close()
            bff_module.repo, bff_module.local_pipeline = prev_repo, prev_pipe
