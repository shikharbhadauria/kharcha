"""Sessions, Google OAuth (sign-in + Gmail read-only), and encryption of stored Gmail tokens.

Session tokens are stateless HMAC-signed blobs (``<payload>.<sig>``) carried as
``Authorization: Bearer`` headers. The frontend and API live on different domains in
production, so a header is simpler and safer here than third-party cookies.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger("kharcha.auth")

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
LOGIN_SCOPES = "openid email profile"

SESSION_TTL_SECONDS = 30 * 24 * 3600
STATE_TTL_SECONDS = 15 * 60
_DEV_SECRET = "kharcha-dev-secret-do-not-use-in-production"


def is_production() -> bool:
    return os.getenv("KHARCHA_ENV", "").strip().lower() in {"prod", "production"}


def _secret() -> bytes:
    secret = os.getenv("KHARCHA_SECRET_KEY", "").strip()
    if not secret:
        if is_production():
            raise RuntimeError("KHARCHA_SECRET_KEY must be set when KHARCHA_ENV=production")
        secret = _DEV_SECRET
    return secret.encode("utf-8")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def sign(payload: dict[str, Any], *, ttl: int, purpose: str) -> str:
    body = dict(payload, exp=int(time.time()) + ttl, pur=purpose)
    raw = _b64(json.dumps(body, separators=(",", ":")).encode("utf-8"))
    sig = _b64(hmac.new(_secret(), raw.encode("ascii"), hashlib.sha256).digest())
    return f"{raw}.{sig}"


def verify(token: str, *, purpose: str) -> dict[str, Any] | None:
    try:
        raw, sig = token.rsplit(".", 1)
    except ValueError:
        return None
    expected = _b64(hmac.new(_secret(), raw.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        body = json.loads(_unb64(raw))
    except (ValueError, json.JSONDecodeError):
        return None
    if body.get("pur") != purpose or int(body.get("exp", 0)) < time.time():
        return None
    return body


def issue_session(user_id: str) -> str:
    return sign({"uid": user_id}, ttl=SESSION_TTL_SECONDS, purpose="session")


def session_user_id(token: str) -> str | None:
    body = verify(token, purpose="session")
    return body.get("uid") if body else None


# --------------------------------------------------------------------------- encryption
def _fernet() -> Fernet:
    explicit = os.getenv("KHARCHA_ENCRYPTION_KEY", "").strip()
    if explicit:
        return Fernet(explicit.encode("ascii"))
    derived = hashlib.sha256(b"kharcha-token-encryption|" + _secret()).digest()
    return Fernet(base64.urlsafe_b64encode(derived))


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(value: str) -> str | None:
    try:
        return _fernet().decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return None


# --------------------------------------------------------------------------- Google OAuth
def google_client() -> tuple[str, str] | None:
    cid = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    secret = os.getenv("GOOGLE_CLIENT_SECRET", "").strip()
    return (cid, secret) if cid and secret else None


def public_api_url() -> str:
    return os.getenv("PUBLIC_API_URL", "http://localhost:8000").rstrip("/")


def frontend_url() -> str:
    return os.getenv("FRONTEND_URL", "http://localhost:3000").rstrip("/")


def redirect_uri() -> str:
    return f"{public_api_url()}/auth/google/callback"


def google_auth_url(*, mode: str, user_id: str | None = None) -> str:
    """mode='login' asks only for identity; mode='gmail' adds gmail.readonly with offline access."""
    client = google_client()
    if client is None:
        raise RuntimeError("Google OAuth is not configured")
    state = sign({"mode": mode, "uid": user_id}, ttl=STATE_TTL_SECONDS, purpose="oauth_state")
    params = {
        "client_id": client[0],
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "state": state,
        "include_granted_scopes": "true",
    }
    if mode == "gmail":
        params.update(scope=f"{LOGIN_SCOPES} {GMAIL_READONLY_SCOPE}", access_type="offline", prompt="consent")
    else:
        params.update(scope=LOGIN_SCOPES, prompt="select_account")
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str) -> dict[str, Any]:
    client = google_client()
    if client is None:
        raise RuntimeError("Google OAuth is not configured")
    with httpx.Client(timeout=15.0) as http:
        resp = http.post(
            GOOGLE_TOKEN_URL,
            data={
                "code": code,
                "client_id": client[0],
                "client_secret": client[1],
                "redirect_uri": redirect_uri(),
                "grant_type": "authorization_code",
            },
        )
        resp.raise_for_status()
        return resp.json()


def fetch_userinfo(access_token: str) -> dict[str, Any]:
    with httpx.Client(timeout=15.0) as http:
        resp = http.get(GOOGLE_USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"})
        resp.raise_for_status()
        return resp.json()


def refresh_access_token(refresh_token: str) -> str:
    client = google_client()
    if client is None:
        raise RuntimeError("Google OAuth is not configured")
    with httpx.Client(timeout=15.0) as http:
        resp = http.post(
            GOOGLE_TOKEN_URL,
            data={
                "client_id": client[0],
                "client_secret": client[1],
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
        )
        resp.raise_for_status()
        return resp.json()["access_token"]


def revoke_token(token: str) -> None:
    try:
        with httpx.Client(timeout=10.0) as http:
            http.post(GOOGLE_REVOKE_URL, params={"token": token})
    except httpx.HTTPError:  # best effort; the user can also revoke at myaccount.google.com
        log.warning("Google token revoke failed")
