"""Authentication helpers: scoped customer JWTs (INV-02), Google OAuth2/OIDC with PKCE, and IAP/staff auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4

import jwt
from fastapi import Header, HTTPException, Query, Request, status

from ecom_support import config

OAUTH_USER_COOKIE = "ecom_oauth_user"
OAUTH_TX_COOKIE = "ecom_oauth_tx"
GOOGLE_AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"


def create_customer_token(session_id: str, customer_id: str) -> tuple[str, str]:
    """Create a session-scoped customer JWT and return (token, jti)."""
    now = datetime.now(timezone.utc)
    jti = str(uuid4())
    payload = {
        "sub": customer_id,
        "session_id": session_id,
        "jti": jti,
        "scope": "customer:support",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=config.CUSTOMER_TOKEN_TTL_HOURS)).timestamp()),
    }
    token = jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)
    return token, jti


def verify_customer_token(token: str, expected_session_id: str | None = None) -> dict:
    """Validate customer JWT and optionally bind it to expected_session_id."""
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired customer token: {exc}",
        ) from exc

    if payload.get("scope") != "customer:support" or not payload.get("sub"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token lacks customer:support scope.",
        )
    if expected_session_id and payload.get("session_id") != expected_session_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token is not authorized for this support session.",
        )
    return payload


def extract_customer_token(
    authorization: str | None = Header(default=None),
    token: str | None = Query(default=None),
) -> str:
    if authorization and authorization.lower().startswith("bearer "):
        return authorization.split(" ", 1)[1].strip()
    if token:
        return token.strip()
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing customer session token.",
    )


# ---------------------------------------------------------------------------
# Google OAuth 2.0 / OIDC (Authorization Code + PKCE + ID Token Verification)
# ---------------------------------------------------------------------------


def sanitize_next_path(next_path: str | None) -> str:
    """Allow only relative single-slash paths to prevent open-redirect attacks."""
    if not next_path:
        return "/"
    cleaned = next_path.strip()
    if not cleaned.startswith("/") or cleaned.startswith("//"):
        return "/"
    return cleaned


def generate_pkce_pair() -> tuple[str, str]:
    """Return (code_verifier, S256_code_challenge)."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def create_oauth_tx_token(
    *, state: str, nonce: str, code_verifier: str, next_path: str
) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "scope": "oauth:tx",
        "state": state,
        "nonce": nonce,
        "code_verifier": code_verifier,
        "next_path": sanitize_next_path(next_path),
        "exp": int((now + timedelta(minutes=10)).timestamp()),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def verify_oauth_tx_token(token: str) -> dict[str, Any]:
    try:
        payload = jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid or expired OAuth transaction state: {exc}",
        ) from exc
    if payload.get("scope") != "oauth:tx":
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid OAuth state scope.")
    return payload


def build_google_auth_url(
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    nonce: str,
    code_challenge: str,
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    return f"{GOOGLE_AUTH_ENDPOINT}?{urlencode(params)}"


def verify_google_id_token(id_token_str: str, expected_nonce: str | None = None) -> dict[str, Any]:
    """Cryptographically verify a Google OIDC ID token (signature, aud, iss, exp, email_verified)."""
    if not config.GOOGLE_OAUTH_CLIENT_ID:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="GOOGLE_OAUTH_CLIENT_ID is not configured.",
        )
    try:
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        claims = id_token.verify_oauth2_token(
            id_token_str,
            google_requests.Request(),
            audience=config.GOOGLE_OAUTH_CLIENT_ID,
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid Google ID token: {exc}",
        ) from exc

    if claims.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Untrusted ID token issuer.")

    if not claims.get("email_verified"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Google email is not verified.")

    if expected_nonce and claims.get("nonce") != expected_nonce:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="OAuth nonce mismatch.")

    email = str(claims.get("email", "")).strip().lower()
    if not email:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing email claim in ID token.")

    if config.OAUTH_ALLOWED_EMAILS and email not in config.OAUTH_ALLOWED_EMAILS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your Google account is not authorized for this application.",
        )

    return {
        "sub": str(claims["sub"]),
        "email": email,
        "name": str(claims.get("name") or email.split("@")[0]),
        "picture": str(claims.get("picture") or ""),
    }


def create_oauth_session_cookie(user_info: dict[str, Any]) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "scope": "oauth:verified",
        "sub": user_info["sub"],
        "email": user_info["email"],
        "name": user_info.get("name", ""),
        "picture": user_info.get("picture", ""),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(hours=8)).timestamp()),
    }
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM)


def get_verified_oauth_user(request: Request) -> dict[str, Any] | None:
    """Extract and validate the signed OAuth session cookie (or Bearer Google ID token)."""
    cookie_val = request.cookies.get(OAUTH_USER_COOKIE)
    if cookie_val:
        try:
            payload = jwt.decode(cookie_val, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
            if payload.get("scope") == "oauth:verified" and payload.get("email"):
                email = str(payload["email"]).strip().lower()
                if config.OAUTH_ALLOWED_EMAILS and email not in config.OAUTH_ALLOWED_EMAILS:
                    return None
                return payload
        except jwt.PyJWTError:
            return None

    auth_hdr = request.headers.get("authorization", "")
    if auth_hdr.lower().startswith("bearer ") and config.GOOGLE_OAUTH_CLIENT_ID:
        candidate = auth_hdr.split(" ", 1)[1].strip()
        # Only treat as Google ID token if it is not one of our internal customer:support JWTs
        try:
            jwt.decode(candidate, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM])
            return None
        except jwt.PyJWTError:
            try:
                return verify_google_id_token(candidate)
            except HTTPException:
                return None

    return None


def verify_staff_identity(
    request: Request,
    x_goog_authenticated_user_email: str | None = Header(default=None),
    x_staff_email: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> str:
    """Verify supervisor/admin identity via IAP, verified Google OAuth session, Secret Manager token, or dev bypass."""
    if x_goog_authenticated_user_email:
        raw_email = x_goog_authenticated_user_email
        if ":" in raw_email:
            raw_email = raw_email.split(":", 1)[1]
        email = raw_email.strip().lower()
        if config.ALLOWED_STAFF_EMAILS and email not in config.ALLOWED_STAFF_EMAILS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Staff user is not authorized for supervisor console.",
            )
        return email

    oauth_user = get_verified_oauth_user(request)
    if oauth_user:
        email = str(oauth_user["email"]).strip().lower()
        if config.ALLOWED_STAFF_EMAILS and email not in config.ALLOWED_STAFF_EMAILS:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Signed-in Google account is not authorized for supervisor console.",
            )
        return email

    if config.ADMIN_ACCESS_TOKEN:
        if x_admin_token and hmac.compare_digest(x_admin_token.strip(), config.ADMIN_ACCESS_TOKEN):
            return (x_staff_email or "supervisor@retail-eu.com").strip().lower()

        if authorization:
            scheme, _, value = authorization.partition(" ")
            scheme_l = scheme.lower()
            if scheme_l == "bearer" and hmac.compare_digest(value.strip(), config.ADMIN_ACCESS_TOKEN):
                return (x_staff_email or "supervisor@retail-eu.com").strip().lower()
            if scheme_l == "basic":
                try:
                    decoded = base64.b64decode(value.strip()).decode("utf-8")
                    username, _, password = decoded.partition(":")
                    if hmac.compare_digest(password.strip(), config.ADMIN_ACCESS_TOKEN):
                        return (username.strip() or "supervisor@retail-eu.com").lower()
                except Exception:
                    pass

        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Supervisor authentication required.",
            headers={"WWW-Authenticate": 'Basic realm="EU Retail Supervisor Console"'},
        )

    if config.ADMIN_BYPASS_DEV_AUTH:
        if x_staff_email:
            email = x_staff_email.strip().lower()
            if config.ALLOWED_STAFF_EMAILS and email not in config.ALLOWED_STAFF_EMAILS:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Staff user is not authorized for supervisor console.",
                )
            return email
        return "dev-supervisor@retail-eu.local"

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing staff authentication.",
    )
