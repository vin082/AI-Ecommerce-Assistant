"""Step 5 tests: Google OAuth 2.0 / OIDC PKCE login, CSRF state, open-redirect guard, & INV-02 binding."""

from __future__ import annotations

import tempfile
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from ecom_support import auth as auth_module
from ecom_support import config as cfg
from ecom_support.storage import ArtifactStore, SupportRepository
from services.ingestion.pipeline import KnowledgeIngestionPipeline
from services.ingestion.seed_data import seed_demo_environment
from services.orders_gateway.gateway import OrdersGateway
from services.support_agent.agent import CustomerSupportAgent
from services.web_bff import app as bff_module


def _swap_bff_state(tmp: str):
    test_repo = SupportRepository(database_url=f"sqlite:///{tmp}/oauth.db")
    test_art = ArtifactStore(bucket_name="", local_dir=f"{tmp}/art")
    prev = (
        bff_module.repo,
        bff_module.artifacts,
        bff_module.local_pipeline,
        bff_module.local_gateway,
        bff_module.local_agent,
    )
    bff_module.repo = test_repo
    bff_module.artifacts = test_art
    bff_module.local_pipeline = KnowledgeIngestionPipeline(repo=test_repo, artifacts=test_art)
    bff_module.local_gateway = OrdersGateway(repo=test_repo)
    bff_module.local_agent = CustomerSupportAgent(repo=test_repo, gateway=bff_module.local_gateway)
    seed_demo_environment(test_repo, bff_module.local_pipeline)
    return test_repo, prev


def _restore_bff_state(test_repo: SupportRepository, prev) -> None:
    test_repo.close()
    (
        bff_module.repo,
        bff_module.artifacts,
        bff_module.local_pipeline,
        bff_module.local_gateway,
        bff_module.local_agent,
    ) = prev


def test_oauth_redirect_pkce_csrf_and_open_redirect_protection(monkeypatch) -> None:
    prev_req = cfg.REQUIRE_OAUTH_LOGIN
    prev_cid = cfg.GOOGLE_OAUTH_CLIENT_ID
    prev_csec = cfg.GOOGLE_OAUTH_CLIENT_SECRET
    with tempfile.TemporaryDirectory() as tmp:
        test_repo, prev = _swap_bff_state(tmp)
        try:
            cfg.REQUIRE_OAUTH_LOGIN = True
            cfg.GOOGLE_OAUTH_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
            cfg.GOOGLE_OAUTH_CLIENT_SECRET = "test-client-secret"

            client = TestClient(bff_module.app, follow_redirects=False)

            # 1. Unauthenticated / and /supervisor redirect to /auth/login
            r_home = client.get("/")
            assert r_home.status_code == 302
            assert r_home.headers["location"] == "/auth/login?next=/"

            r_sup = client.get("/supervisor")
            assert r_sup.status_code == 302
            assert r_sup.headers["location"] == "/auth/login?next=/supervisor"

            assert client.post("/api/v1/customer/sessions", json={}).status_code == 401

            # 2. Open-redirect attempt on /auth/login is neutralized to "/"
            r_login = client.get("/auth/login?next=https://evil.example.com/phish")
            assert r_login.status_code == 302
            auth_url = urlparse(r_login.headers["location"])
            assert auth_url.netloc == "accounts.google.com"
            qs = parse_qs(auth_url.query)
            assert qs["code_challenge_method"] == ["S256"]
            state = qs["state"][0]

            tx_payload = auth_module.verify_oauth_tx_token(client.cookies.get(auth_module.OAUTH_TX_COOKIE))
            assert tx_payload["next_path"] == "/"

            # 3. Mismatched CSRF state is rejected
            r_bad_state = client.get(f"/auth/callback?code=abc&state=wrong-state")
            assert r_bad_state.status_code == 400
        finally:
            _restore_bff_state(test_repo, prev)
            cfg.REQUIRE_OAUTH_LOGIN = prev_req
            cfg.GOOGLE_OAUTH_CLIENT_ID = prev_cid
            cfg.GOOGLE_OAUTH_CLIENT_SECRET = prev_csec


def test_oauth_callback_verifies_google_token_and_binds_customer_and_staff(monkeypatch) -> None:
    prev_req = cfg.REQUIRE_OAUTH_LOGIN
    prev_cid = cfg.GOOGLE_OAUTH_CLIENT_ID
    prev_csec = cfg.GOOGLE_OAUTH_CLIENT_SECRET
    prev_staff = cfg.ALLOWED_STAFF_EMAILS
    with tempfile.TemporaryDirectory() as tmp:
        test_repo, prev = _swap_bff_state(tmp)
        try:
            cfg.REQUIRE_OAUTH_LOGIN = True
            cfg.GOOGLE_OAUTH_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
            cfg.GOOGLE_OAUTH_CLIENT_SECRET = "test-client-secret"
            cfg.ALLOWED_STAFF_EMAILS = {"supervisor@retail-eu.com"}

            client = TestClient(bff_module.app, follow_redirects=False)

            r_login = client.get("/auth/login?next=/")
            qs = parse_qs(urlparse(r_login.headers["location"]).query)
            state = qs["state"][0]
            tx = auth_module.verify_oauth_tx_token(client.cookies.get(auth_module.OAUTH_TX_COOKIE))
            expected_verifier = [tx["code_verifier"]]

            # Mock Google token endpoint + Google ID token verification
            class _FakeTokenResp:
                status_code = 200
                text = ""

                def json(self):
                    return {"id_token": "fake-google-id-token"}

            async def _fake_post(self, url, data=None, **kwargs):
                assert data["code"] == "valid-auth-code"
                assert data["code_verifier"] == expected_verifier[0]
                return _FakeTokenResp()

            import httpx
            from google.oauth2 import id_token

            monkeypatch.setattr(httpx.AsyncClient, "post", _fake_post)
            monkeypatch.setattr(
                id_token,
                "verify_oauth2_token",
                lambda tok, req, audience=None: {
                    "iss": "https://accounts.google.com",
                    "aud": audience,
                    "sub": "google-sub-999",
                    "email": "shopper@gmail.com",
                    "email_verified": True,
                    "name": "External Shopper",
                    "nonce": tx["nonce"],
                },
            )

            r_cb = client.get(f"/auth/callback?code=valid-auth-code&state={state}")
            assert r_cb.status_code == 302
            assert r_cb.headers["location"] == "/"

            # Authenticated / renders Verified badge and /auth/me confirms identity
            me = client.get("/auth/me").json()
            assert me["authenticated"] is True
            assert me["email"] == "shopper@gmail.com"
            assert "Verified Google OAuth" in client.get("/").text

            # INV-02: Even if client sends cust-fr-202, session binds to verified Google user!
            sess = client.post("/api/v1/customer/sessions", json={"customer_id": "cust-fr-202"})
            assert sess.status_code == 200
            sess_data = sess.json()
            assert sess_data["customer_id"].startswith("oauth-")
            assert sess_data["verified_email"] == "shopper@gmail.com"
            assert len(sess_data["orders"]) == 2

            # External shopper is blocked from /supervisor (not in ALLOWED_STAFF_EMAILS)
            assert client.get("/supervisor").status_code == 403

            # Sign in as authorized supervisor -> /supervisor returns 200
            r_login_sup = client.get("/auth/login?next=/supervisor")
            qs2 = parse_qs(urlparse(r_login_sup.headers["location"]).query)
            tx2 = auth_module.verify_oauth_tx_token(client.cookies.get(auth_module.OAUTH_TX_COOKIE))
            expected_verifier[0] = tx2["code_verifier"]
            monkeypatch.setattr(
                id_token,
                "verify_oauth2_token",
                lambda tok, req, audience=None: {
                    "iss": "https://accounts.google.com",
                    "aud": audience,
                    "sub": "google-sub-sup",
                    "email": "supervisor@retail-eu.com",
                    "email_verified": True,
                    "name": "EU Supervisor",
                    "nonce": tx2["nonce"],
                },
            )
            r_cb2 = client.get(f"/auth/callback?code=valid-auth-code&state={qs2['state'][0]}")
            assert r_cb2.status_code == 302
            assert client.get("/supervisor").status_code == 200
        finally:
            _restore_bff_state(test_repo, prev)
            cfg.REQUIRE_OAUTH_LOGIN = prev_req
            cfg.GOOGLE_OAUTH_CLIENT_ID = prev_cid
            cfg.GOOGLE_OAUTH_CLIENT_SECRET = prev_csec
            cfg.ALLOWED_STAFF_EMAILS = prev_staff
