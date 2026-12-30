"""Web Frontend & BFF Service (`web-bff`): Customer SSE Chat, Action Confirmation, & Supervisor HITL Console."""

from __future__ import annotations

import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from fastapi.templating import Jinja2Templates

from ecom_support import config
from ecom_support.auth import (
    GOOGLE_TOKEN_ENDPOINT,
    OAUTH_TX_COOKIE,
    OAUTH_USER_COOKIE,
    build_google_auth_url,
    create_customer_token,
    create_oauth_session_cookie,
    create_oauth_tx_token,
    extract_customer_token,
    generate_pkce_pair,
    get_verified_oauth_user,
    sanitize_next_path,
    verify_customer_token,
    verify_google_id_token,
    verify_oauth_tx_token,
    verify_staff_identity,
)
from ecom_support.models import (
    ConfirmActionRequest,
    CreateSessionRequest,
    Customer,
    CustomerTurnRequest,
    HitlDecisionRequest,
    KnowledgeDocumentInput,
    Order,
    OrderItem,
    OrderStatus,
    ShippingAddress,
)
from ecom_support.storage import ArtifactStore, SupportRepository, hash_identifier
from services.hitl_worker.worker import HitlSupervisorService
from services.ingestion.pipeline import KnowledgeIngestionPipeline
from services.ingestion.seed_data import seed_demo_environment
from services.orders_gateway.gateway import OrdersGateway
from services.support_agent.agent import CustomerSupportAgent

TEMPLATES_DIR = Path(__file__).parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

repo = SupportRepository()
artifacts = ArtifactStore()
local_pipeline = KnowledgeIngestionPipeline(repo=repo, artifacts=artifacts)
local_gateway = OrdersGateway(repo=repo)
local_agent = CustomerSupportAgent(repo=repo, gateway=local_gateway)
local_hitl = HitlSupervisorService(repo=repo)


def ensure_demo_seeded() -> None:
    """Seed EU demo customers, orders, and dual-corpus knowledge if any core seed data is missing."""
    if not repo.get_customer("cust-de-101") or not repo.query_active_chunks(country_code="DE"):
        seed_demo_environment(repo, local_pipeline)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not config.USE_MOCK_LLM:
        config.check_eu_residency()
    ensure_demo_seeded()
    yield


app = FastAPI(title="EU E-Com Customer Support BFF", version="0.1.0", lifespan=lifespan)


def _cloud_run_auth_headers(audience_url: str) -> dict[str, str]:
    if not audience_url.startswith("https://"):
        return {}
    try:
        from google.auth.transport.requests import Request as GoogleAuthRequest
        from google.oauth2 import id_token

        token = id_token.fetch_id_token(GoogleAuthRequest(), audience_url)
        return {"Authorization": f"Bearer {token}"}
    except Exception:
        return {}


def _is_https_request(request: Request) -> bool:
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip().lower()
    return proto == "https"


def _resolve_oauth_redirect_uri(request: Request) -> str:
    if config.OAUTH_REDIRECT_URI:
        return config.OAUTH_REDIRECT_URI
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    scheme = "https" if _is_https_request(request) else request.url.scheme
    return f"{scheme}://{host}/auth/callback"


def _ensure_oauth_customer_and_orders(oauth_user: dict[str, Any]) -> Customer:
    """Provision a verified external shopper record + sample EU orders for testing."""
    email = str(oauth_user["email"]).strip().lower()
    cid = f"oauth-{hash_identifier(email)[:12]}"
    existing = repo.get_customer(cid)
    if not existing:
        customer = Customer(
            customer_id=cid,
            full_name=str(oauth_user.get("name") or email.split("@")[0]),
            email=email,
            country_code="DE",
            refunds_last_30d=0,
        )
        repo.upsert_customer(customer)
    else:
        customer = existing

    if not repo.list_orders_for_customer(cid, limit=1):
        now = datetime.now(timezone.utc)
        suffix = hash_identifier(email)[:4].upper()
        sample_orders = [
            Order(
                order_id=f"ORD-{suffix}-1",
                customer_id=cid,
                status=OrderStatus.DELIVERED,
                total_eur=39.90,
                country_code="DE",
                shipping_address=ShippingAddress(
                    street="Friedrichstrasse 10", city="Berlin", postal_code="10117", country_code="DE"
                ),
                items=[
                    OrderItem(
                        sku="SKU-KETTLE-200",
                        name="Glass Electric Kettle 1.7L",
                        quantity=1,
                        unit_price_eur=39.90,
                        category="kitchen",
                    )
                ],
                placed_at=now - timedelta(days=9),
                delivered_at=now - timedelta(days=5),
            ),
            Order(
                order_id=f"ORD-{suffix}-2",
                customer_id=cid,
                status=OrderStatus.DELIVERED,
                total_eur=149.00,
                country_code="DE",
                shipping_address=ShippingAddress(
                    street="Friedrichstrasse 10", city="Berlin", postal_code="10117", country_code="DE"
                ),
                items=[
                    OrderItem(
                        sku="SKU-BLEND-900",
                        name="ProBlend 900W Espresso & Blender",
                        quantity=1,
                        unit_price_eur=149.00,
                        category="appliances",
                    )
                ],
                placed_at=now - timedelta(days=14),
                delivered_at=now - timedelta(days=8),
            ),
        ]
        for order in sample_orders:
            repo.upsert_order(order)
    return customer


@app.get("/health")
@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "web-bff",
        "location": config.LOCATION,
        "llm_location": config.LLM_LOCATION,
        "llm_model": config.LLM_MODEL_NAME,
        "db_backend": "postgres-pgvector" if repo.is_postgres else "sqlite-local",
        "oauth_required": config.REQUIRE_OAUTH_LOGIN,
    }


@app.get("/auth/login")
async def oauth_login(request: Request, next: str = "/") -> RedirectResponse:
    if not config.GOOGLE_OAUTH_CLIENT_ID or not config.GOOGLE_OAUTH_CLIENT_SECRET:
        raise HTTPException(
            status_code=500,
            detail="Google OAuth is enabled but GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET are missing.",
        )
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)
    code_verifier, code_challenge = generate_pkce_pair()
    redirect_uri = _resolve_oauth_redirect_uri(request)
    tx_token = create_oauth_tx_token(
        state=state,
        nonce=nonce,
        code_verifier=code_verifier,
        next_path=next,
    )
    auth_url = build_google_auth_url(
        client_id=config.GOOGLE_OAUTH_CLIENT_ID,
        redirect_uri=redirect_uri,
        state=state,
        nonce=nonce,
        code_challenge=code_challenge,
    )
    resp = RedirectResponse(url=auth_url, status_code=302)
    resp.set_cookie(
        key=OAUTH_TX_COOKIE,
        value=tx_token,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        max_age=600,
    )
    return resp


@app.get("/auth/callback")
async def oauth_callback(
    request: Request,
    code: str = "",
    state: str = "",
    error: str = "",
) -> RedirectResponse:
    if error:
        raise HTTPException(status_code=401, detail=f"Google OAuth sign-in declined: {error}")
    tx_cookie = request.cookies.get(OAUTH_TX_COOKIE)
    if not tx_cookie:
        raise HTTPException(status_code=400, detail="Missing OAuth transaction state cookie.")

    tx = verify_oauth_tx_token(tx_cookie)
    if not state or state != tx.get("state"):
        raise HTTPException(status_code=400, detail="OAuth state mismatch (CSRF check failed).")
    if not code:
        raise HTTPException(status_code=400, detail="Missing authorization code.")

    redirect_uri = _resolve_oauth_redirect_uri(request)
    async with httpx.AsyncClient(timeout=15.0) as client:
        token_resp = await client.post(
            GOOGLE_TOKEN_ENDPOINT,
            data={
                "code": code,
                "client_id": config.GOOGLE_OAUTH_CLIENT_ID,
                "client_secret": config.GOOGLE_OAUTH_CLIENT_SECRET,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": tx["code_verifier"],
            },
        )
    if token_resp.status_code >= 400:
        raise HTTPException(status_code=401, detail=f"Google token exchange failed: {token_resp.text}")

    id_token_str = token_resp.json().get("id_token", "")
    if not id_token_str:
        raise HTTPException(status_code=401, detail="Google response missing id_token.")

    user_info = verify_google_id_token(id_token_str, expected_nonce=tx.get("nonce"))
    session_cookie = create_oauth_session_cookie(user_info)
    target = sanitize_next_path(tx.get("next_path"))

    resp = RedirectResponse(url=target, status_code=302)
    resp.set_cookie(
        key=OAUTH_USER_COOKIE,
        value=session_cookie,
        httponly=True,
        secure=_is_https_request(request),
        samesite="lax",
        max_age=8 * 3600,
    )
    resp.delete_cookie(key=OAUTH_TX_COOKIE)
    return resp


@app.get("/auth/logout")
async def oauth_logout() -> RedirectResponse:
    resp = RedirectResponse(url="/", status_code=302)
    resp.delete_cookie(key=OAUTH_USER_COOKIE)
    resp.delete_cookie(key=OAUTH_TX_COOKIE)
    return resp


@app.get("/auth/me")
async def oauth_me(request: Request) -> dict[str, Any]:
    oauth_user = get_verified_oauth_user(request)
    return {
        "authenticated": oauth_user is not None,
        "oauth_required": config.REQUIRE_OAUTH_LOGIN,
        "email": oauth_user.get("email") if oauth_user else None,
        "name": oauth_user.get("name") if oauth_user else None,
    }


@app.get("/", response_class=HTMLResponse)
async def customer_chat_page(request: Request) -> Response:
    ensure_demo_seeded()
    oauth_user = get_verified_oauth_user(request)
    if config.REQUIRE_OAUTH_LOGIN and not oauth_user:
        return RedirectResponse(url="/auth/login?next=/", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="customer.html",
        context={
            "oauth_user": oauth_user,
            "oauth_required": config.REQUIRE_OAUTH_LOGIN,
            "oauth_configured": bool(config.GOOGLE_OAUTH_CLIENT_ID and config.GOOGLE_OAUTH_CLIENT_SECRET),
        },
    )


@app.get("/supervisor", response_class=HTMLResponse)
async def supervisor_page(request: Request) -> Response:
    ensure_demo_seeded()
    oauth_user = get_verified_oauth_user(request)
    has_iap_or_auth = bool(
        request.headers.get("x-goog-authenticated-user-email")
        or request.headers.get("authorization")
        or request.headers.get("x-admin-token")
    )
    if config.REQUIRE_OAUTH_LOGIN and not oauth_user and not has_iap_or_auth:
        return RedirectResponse(url="/auth/login?next=/supervisor", status_code=302)

    staff_email = verify_staff_identity(
        request=request,
        x_goog_authenticated_user_email=request.headers.get("x-goog-authenticated-user-email"),
        x_staff_email=request.headers.get("x-staff-email"),
        x_admin_token=request.headers.get("x-admin-token"),
        authorization=request.headers.get("authorization"),
    )
    return templates.TemplateResponse(
        request=request,
        name="supervisor.html",
        context={"staff_email": staff_email, "oauth_user": oauth_user},
    )


# ---------------------------------------------------------------------------
# Customer API (Scoped JWT required; INV-02 binds customer_id from token sub)
# ---------------------------------------------------------------------------


@app.post("/api/v1/customer/sessions")
async def create_customer_session(
    request: Request,
    req: CreateSessionRequest | None = None,
) -> dict[str, Any]:
    ensure_demo_seeded()
    oauth_user = get_verified_oauth_user(request)
    if config.REQUIRE_OAUTH_LOGIN and not oauth_user:
        raise HTTPException(
            status_code=401,
            detail="Google OAuth sign-in required. Open /auth/login first.",
        )

    if oauth_user:
        # INV-02: Bind customer_id strictly from verified OAuth identity, ignoring client body
        customer = _ensure_oauth_customer_and_orders(oauth_user)
    else:
        requested_cid = (req.customer_id if req and req.customer_id else "cust-de-101").strip()
        customer = repo.get_customer(requested_cid)
        if not customer:
            raise HTTPException(status_code=404, detail=f"Customer '{requested_cid}' not found")

    session_id = repo.create_session(customer_id=customer.customer_id, country_code=customer.country_code)
    token, jti = create_customer_token(session_id=session_id, customer_id=customer.customer_id)
    repo.set_session_jti(session_id, jti)
    orders = local_gateway.list_customer_orders(customer.customer_id)
    return {
        "session_id": session_id,
        "customer_id": customer.customer_id,
        "customer_name": customer.full_name,
        "verified_email": oauth_user.get("email") if oauth_user else None,
        "country_code": customer.country_code,
        "customer_token": token,
        "orders": [o.model_dump(mode="json") for o in orders],
    }


@app.get("/api/v1/customer/sessions/{session_id}")
async def get_customer_session(
    session_id: str,
    token: str = Depends(extract_customer_token),
) -> dict[str, Any]:
    claims = verify_customer_token(token, expected_session_id=session_id)
    customer_id = claims["sub"]
    sess = repo.get_session(session_id)
    if not sess or sess["customer_id"] != customer_id:
        raise HTTPException(status_code=404, detail="Support session not found")
    orders = local_gateway.list_customer_orders(customer_id)
    return {
        "session_id": session_id,
        "customer_id": customer_id,
        "country_code": sess["country_code"],
        "turns": [t.model_dump(mode="json") for t in sess["turns"]],
        "orders": [o.model_dump(mode="json") for o in orders],
    }


@app.post("/api/v1/customer/sessions/{session_id}/turns")
async def submit_customer_turn(
    session_id: str,
    req: CustomerTurnRequest,
    token: str = Depends(extract_customer_token),
) -> StreamingResponse:
    claims = verify_customer_token(token, expected_session_id=session_id)
    customer_id = claims["sub"]

    async def event_stream():
        if config.SUPPORT_AGENT_URL:
            headers = _cloud_run_auth_headers(config.SUPPORT_AGENT_URL)
            headers["X-Customer-Id"] = customer_id
            async with httpx.AsyncClient(timeout=30.0) as client:
                async with client.stream(
                    "POST",
                    f"{config.SUPPORT_AGENT_URL}/internal/sessions/{session_id}/turns/stream",
                    headers=headers,
                    json=req.model_dump(mode="json"),
                ) as resp:
                    async for line in resp.aiter_lines():
                        yield line + "\n"
            return

        try:
            async for item in local_agent.stream_turn(
                session_id=session_id,
                customer_id=customer_id,
                raw_message=req.message,
            ):
                yield f"event: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
        except Exception as exc:
            yield f"event: error\ndata: {json.dumps({'detail': str(exc)})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.post("/api/v1/customer/actions/{proposal_id}/confirm")
async def confirm_customer_action(
    proposal_id: str,
    req: ConfirmActionRequest,
    token: str = Depends(extract_customer_token),
) -> dict[str, Any]:
    claims = verify_customer_token(token)
    customer_id = claims["sub"]

    if config.ORDERS_GATEWAY_URL:
        headers = _cloud_run_auth_headers(config.ORDERS_GATEWAY_URL)
        headers["X-Customer-Id"] = customer_id
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{config.ORDERS_GATEWAY_URL}/internal/actions/{proposal_id}/confirm",
                headers=headers,
                json=req.model_dump(mode="json"),
            )
            if resp.status_code >= 400:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            return resp.json()

    try:
        return local_gateway.confirm_action(
            proposal_id=proposal_id,
            customer_id=customer_id,
            idempotency_key=req.idempotency_key,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/customer/actions/{proposal_id}/cancel")
async def cancel_customer_action(
    proposal_id: str,
    token: str = Depends(extract_customer_token),
) -> dict[str, Any]:
    claims = verify_customer_token(token)
    customer_id = claims["sub"]
    try:
        updated = local_gateway.cancel_proposal(proposal_id=proposal_id, customer_id=customer_id)
        return {"proposal": updated.model_dump(mode="json"), "status": updated.status.value}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Supervisor / Knowledge Admin API (IAP / Secret Manager Staff Protected)
# ---------------------------------------------------------------------------


@app.get("/api/v1/supervisor/escalations")
async def list_escalations(
    status: str | None = None,
    staff_email: str = Depends(verify_staff_identity),
) -> dict[str, Any]:
    if config.HITL_WORKER_URL:
        params = {"status": status} if status else {}
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(
                f"{config.HITL_WORKER_URL}/internal/escalations",
                headers=_cloud_run_auth_headers(config.HITL_WORKER_URL),
                params=params,
            )
            if resp.status_code >= 400:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            tasks = resp.json()
    else:
        tasks = [t.model_dump(mode="json") for t in local_hitl.list_escalations(status_filter=status)]

    audits = [a.model_dump(mode="json") for a in repo.list_audit_events()[:20]]
    return {"reviewer": staff_email, "escalations": tasks, "audit_events": audits}


@app.post("/api/v1/supervisor/escalations/{task_id}/decide")
async def decide_escalation(
    task_id: str,
    req: HitlDecisionRequest,
    staff_email: str = Depends(verify_staff_identity),
) -> dict[str, Any]:
    if config.HITL_WORKER_URL:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{config.HITL_WORKER_URL}/internal/escalations/{task_id}/decide",
                headers=_cloud_run_auth_headers(config.HITL_WORKER_URL),
                params={"reviewer_email": staff_email},
                json=req.model_dump(mode="json"),
            )
            if resp.status_code >= 400:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            return {"task": resp.json()}

    try:
        decided = local_hitl.decide(
            task_id=task_id,
            decision=req.decision,
            reviewer_email=staff_email,
            notes=req.notes,
        )
        return {"task": decided.model_dump(mode="json")}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/admin/knowledge/ingest")
async def ingest_knowledge_doc(
    doc: KnowledgeDocumentInput,
    staff_email: str = Depends(verify_staff_identity),
) -> dict[str, Any]:
    if config.INGESTION_URL:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{config.INGESTION_URL}/internal/ingest",
                headers=_cloud_run_auth_headers(config.INGESTION_URL),
                json=doc.model_dump(mode="json"),
            )
            if resp.status_code >= 400:
                raise HTTPException(status_code=resp.status_code, detail=resp.text)
            chunks = resp.json()
    else:
        chunks = [c.model_dump(mode="json") for c in local_pipeline.ingest_document(doc)]

    return {
        "ingested_by": staff_email,
        "doc_id": doc.doc_id,
        "version": doc.version,
        "chunks_created": len(chunks),
    }


@app.post("/api/v1/admin/customers/{customer_id}/erase")
async def gdpr_erase_customer(
    customer_id: str,
    staff_email: str = Depends(verify_staff_identity),
) -> dict[str, Any]:
    stats = repo.purge_customer_pii(customer_id)
    return {"triggered_by": staff_email, "customer_id": customer_id, **stats}
