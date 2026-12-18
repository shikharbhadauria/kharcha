"""FastAPI backend for Kharcha (multi-user)."""

from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

from kharcha import auth
from kharcha.agent.coach import (
    CoachAnswer,
    InsightsResponse,
    answer_coach_question,
    generate_insights,
)
from kharcha.agent.watcher import WatcherResult, run_watcher
from kharcha.analytics import AnalyticsSummary, compute_analytics
from kharcha.categorize import CATEGORIES, CATEGORY_BUCKETS
from kharcha.db import Database, get_database
from kharcha.eval import EvalReport, run_eval
from kharcha.ingest.csv_import import ingest_csv_bytes, ingest_pasted_text
from kharcha.ingest.gmail import GmailSyncResult, sync_gmail_alerts
from kharcha.ingest.pipeline import ingest_alert
from kharcha.ingest.seed import seed_demo_data
from kharcha.llm import get_llm_provider
from kharcha.models import IngestOutcome, RawAlert, Source, TransactionRecord
from kharcha.store import KharchaStore, Notification, User, UserStore

log = logging.getLogger("kharcha.api")

SYNC_COOLDOWN = timedelta(minutes=2)


class PasteIngestRequest(BaseModel):
    raw_text: str
    received_at: datetime | None = None


class CategoryUpdateRequest(BaseModel):
    category: str
    remember_merchant: bool = True


class CoachAskRequest(BaseModel):
    question: str
    month: str | None = None


class BatchIngestResponse(BaseModel):
    total: int
    created: int
    deduped: int
    ignored: int
    outcomes: list[IngestOutcome]


class SessionResponse(BaseModel):
    token: str
    user: "MeResponse"


class MeResponse(BaseModel):
    id: str
    email: str | None
    name: str | None
    is_guest: bool
    gmail_connected: bool
    gmail_email: str | None
    gmail_last_sync_at: datetime | None
    sms_forward_url: str
    unread_notifications: int


class SyncResponse(BaseModel):
    gmail: GmailSyncResult | None
    watcher: WatcherResult | None
    skipped_reason: str | None = None


class AuthConfig(BaseModel):
    google_enabled: bool
    guest_enabled: bool
    llm_provider: str


def _batch(outcomes: list[IngestOutcome]) -> BatchIngestResponse:
    return BatchIngestResponse(
        total=len(outcomes),
        created=sum(1 for o in outcomes if o.status == "created"),
        deduped=sum(1 for o in outcomes if o.status == "deduped"),
        ignored=sum(1 for o in outcomes if o.status == "ignored"),
        outcomes=outcomes,
    )


def _guests_enabled() -> bool:
    return os.getenv("KHARCHA_ALLOW_GUESTS", "true").strip().lower() not in {"0", "false", "no"}


class _DailyLimiter:
    """In-memory per-user daily cap (cost guard for LLM calls). Fine for a single instance."""

    def __init__(self, env: str, default: int) -> None:
        self.limit = int(os.getenv(env, str(default)))
        self.counts: dict[tuple[str, str], int] = defaultdict(int)

    def hit(self, user_id: str) -> bool:
        key = (user_id, time.strftime("%Y-%m-%d"))
        if self.counts[key] >= self.limit:
            return False
        self.counts[key] += 1
        return True


def create_app(store: KharchaStore | None = None, db: Database | None = None) -> FastAPI:
    database = db or (store.db if store is not None else get_database())
    users = UserStore(database)
    coach_limiter = _DailyLimiter("KHARCHA_COACH_DAILY_LIMIT", 40)

    app = FastAPI(
        title="Kharcha API",
        version="0.2.0",
        description="AI expense agent: bank/UPI alerts -> tagged transactions -> insights",
    )

    origins_env = os.getenv("KHARCHA_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    allow_origins = [o.strip() for o in origins_env.split(",") if o.strip()]
    allow_origins.append(auth.frontend_url())
    app.add_middleware(
        CORSMiddleware,
        allow_origins=sorted(set(allow_origins)),
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------ auth helpers
    def current_user(authorization: Optional[str] = Header(default=None)) -> User:
        token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else ""
        uid = auth.session_user_id(token) if token else None
        user = users.get(uid) if uid else None
        if user is None:
            raise HTTPException(status_code=401, detail="Sign in required")
        return user

    def user_store(user: User = Depends(current_user)) -> KharchaStore:
        return KharchaStore(database, user_id=user.id)

    def me_view(user: User) -> MeResponse:
        unread = sum(1 for n in KharchaStore(database, user_id=user.id).list_notifications(limit=50) if not n.read)
        return MeResponse(
            id=user.id,
            email=user.email,
            name=user.name,
            is_guest=user.is_guest,
            gmail_connected=user.gmail_connected,
            gmail_email=user.gmail_email,
            gmail_last_sync_at=user.gmail_last_sync_at,
            sms_forward_url=f"{auth.public_api_url()}/ingest/sms/{user.sms_token}",
            unread_notifications=unread,
        )

    def gmail_access_token(user_id: str) -> str | None:
        enc = users.get_gmail_token_enc(user_id)
        refresh = auth.decrypt(enc) if enc else None
        if not refresh:
            return None
        try:
            return auth.refresh_access_token(refresh)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (400, 401):  # revoked or expired grant: mark disconnected
                users.set_gmail(user_id, refresh_token_enc=None, gmail_email=None)
            raise

    def sync_user(user_id: str, *, run_agent: bool = True) -> SyncResponse:
        st = KharchaStore(database, user_id=user_id)
        gmail_result: GmailSyncResult | None = None
        try:
            token = gmail_access_token(user_id)
            if token:
                gmail_result = sync_gmail_alerts(st, access_token=token)
                users.touch_gmail_sync(user_id)
        except (httpx.HTTPError, RuntimeError) as exc:
            log.warning("gmail sync failed for %s: %s", user_id, exc)
            gmail_result = GmailSyncResult(configured=True, message="Couldn't reach Gmail. Try reconnecting it.")
        watcher = run_watcher(st) if run_agent else None
        return SyncResponse(gmail=gmail_result, watcher=watcher)

    # ------------------------------------------------------------------ public
    @app.get("/health")
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "database": "postgres" if database.is_pg else "sqlite",
            "llm_provider": get_llm_provider().provider_name,
            "google_oauth": auth.google_client() is not None,
        }

    @app.get("/auth/config", response_model=AuthConfig)
    def auth_config() -> AuthConfig:
        return AuthConfig(
            google_enabled=auth.google_client() is not None,
            guest_enabled=_guests_enabled(),
            llm_provider=get_llm_provider().provider_name,
        )

    @app.get("/categories")
    def list_categories() -> list[dict[str, str]]:
        return [{"name": c, "bucket": CATEGORY_BUCKETS[c].value} for c in CATEGORIES]

    @app.post("/auth/guest", response_model=SessionResponse)
    def guest_login() -> SessionResponse:
        if not _guests_enabled():
            raise HTTPException(status_code=403, detail="Guest accounts are disabled")
        user = users.create(is_guest=True, name="Guest")
        return SessionResponse(token=auth.issue_session(user.id), user=me_view(user))

    @app.get("/auth/google/login")
    def google_login() -> RedirectResponse:
        if auth.google_client() is None:
            raise HTTPException(status_code=503, detail="Google sign-in is not configured on this server")
        return RedirectResponse(auth.google_auth_url(mode="login"))

    @app.post("/auth/google/gmail")
    def google_gmail_url(user: User = Depends(current_user)) -> dict[str, str]:
        if auth.google_client() is None:
            raise HTTPException(status_code=503, detail="Google sign-in is not configured on this server")
        return {"url": auth.google_auth_url(mode="gmail", user_id=user.id)}

    @app.get("/auth/google/callback")
    def google_callback(code: str | None = None, state: str | None = None, error: str | None = None) -> RedirectResponse:
        dest = f"{auth.frontend_url()}/auth/callback"
        st = auth.verify(state or "", purpose="oauth_state")
        if error or not code or st is None:
            return RedirectResponse(f"{dest}#error={error or 'invalid_state'}")
        try:
            tokens = auth.exchange_code(code)
            info = auth.fetch_userinfo(tokens["access_token"])
        except (httpx.HTTPError, KeyError):
            log.exception("google oauth exchange failed")
            return RedirectResponse(f"{dest}#error=google_exchange_failed")
        if not info.get("email") or not info.get("email_verified", True):
            return RedirectResponse(f"{dest}#error=email_not_verified")

        if st.get("mode") == "gmail" and st.get("uid"):
            user = users.get(st["uid"])
            if user is None:
                return RedirectResponse(f"{dest}#error=unknown_user")
            granted = tokens.get("scope", "")
            refresh = tokens.get("refresh_token")
            if auth.GMAIL_READONLY_SCOPE not in granted or not refresh:
                return RedirectResponse(f"{dest}#error=gmail_not_granted")
            users.set_gmail(user.id, refresh_token_enc=auth.encrypt(refresh), gmail_email=info["email"])
            return RedirectResponse(f"{dest}#token={auth.issue_session(user.id)}&gmail=connected")

        user = users.upsert_google_user(google_sub=str(info["sub"]), email=info["email"], name=info.get("name"))
        return RedirectResponse(f"{dest}#token={auth.issue_session(user.id)}")

    # Per-user SMS forwarding URL (SMS forwarder apps / iOS Shortcuts). The token is the secret.
    @app.post("/ingest/sms/{sms_token}", response_model=IngestOutcome)
    async def ingest_sms(sms_token: str, request: Request) -> IngestOutcome:
        user = users.get_by_sms_token(sms_token)
        if user is None:
            raise HTTPException(status_code=404, detail="Unknown forwarding link")
        raw_body = (await request.body()).decode("utf-8", errors="replace").strip()
        text, received = raw_body, None
        if raw_body.startswith("{"):
            try:
                data: dict[str, Any] = json.loads(raw_body)
            except json.JSONDecodeError:
                raise HTTPException(status_code=400, detail="Invalid JSON") from None
            text = next((str(data[k]) for k in ("raw_text", "text", "message", "body", "msg") if data.get(k)), "")
            if data.get("received_at"):
                try:
                    received = datetime.fromisoformat(str(data["received_at"]))
                except ValueError:
                    received = None
        if not text:
            raise HTTPException(status_code=400, detail="No SMS text found in the request")
        alert = RawAlert(source=Source.SMS, raw_text=text[:2000], received_at=received or datetime.now())
        st = KharchaStore(database, user_id=user.id)
        outcome = ingest_alert(alert, st)
        if outcome.status == "created":
            run_watcher(st)
        return outcome

    @app.post("/cron/sync-all")
    def cron_sync_all(x_cron_secret: Optional[str] = Header(default=None)) -> dict[str, Any]:
        expected = os.getenv("CRON_SECRET", "").strip()
        if not expected or x_cron_secret != expected:
            raise HTTPException(status_code=401, detail="Invalid cron secret")
        results = {"users": 0, "created": 0, "notifications": 0, "errors": 0}
        for uid in users.gmail_user_ids():
            results["users"] += 1
            try:
                res = sync_user(uid)
                results["created"] += res.gmail.created if res.gmail else 0
                results["notifications"] += len(res.watcher.notifications) if res.watcher else 0
            except Exception:  # one user's failure must not stop the batch
                log.exception("cron sync failed for %s", uid)
                results["errors"] += 1
        return results

    # ------------------------------------------------------------------ account
    @app.get("/me", response_model=MeResponse)
    def me(user: User = Depends(current_user)) -> MeResponse:
        return me_view(user)

    @app.delete("/me")
    def delete_me(user: User = Depends(current_user)) -> dict[str, str]:
        enc = users.get_gmail_token_enc(user.id)
        refresh = auth.decrypt(enc) if enc else None
        if refresh:
            auth.revoke_token(refresh)
        users.delete(user.id)
        return {"status": "deleted"}

    @app.post("/me/gmail/disconnect", response_model=MeResponse)
    def disconnect_gmail(user: User = Depends(current_user)) -> MeResponse:
        enc = users.get_gmail_token_enc(user.id)
        refresh = auth.decrypt(enc) if enc else None
        if refresh:
            auth.revoke_token(refresh)
        users.set_gmail(user.id, refresh_token_enc=None, gmail_email=None)
        return me_view(users.get(user.id) or user)

    @app.post("/me/sms-token/rotate", response_model=MeResponse)
    def rotate_sms(user: User = Depends(current_user)) -> MeResponse:
        return me_view(users.rotate_sms_token(user.id) or user)

    @app.post("/me/data/clear")
    def clear_data(db: KharchaStore = Depends(user_store)) -> dict[str, str]:
        db.delete_all_data()
        return {"status": "cleared"}

    @app.post("/sync", response_model=SyncResponse)
    def sync(force: bool = False, user: User = Depends(current_user)) -> SyncResponse:
        if not user.gmail_connected:
            return SyncResponse(gmail=None, watcher=None, skipped_reason="gmail_not_connected")
        if not force and user.gmail_last_sync_at and datetime.now() - user.gmail_last_sync_at < SYNC_COOLDOWN:
            return SyncResponse(gmail=None, watcher=None, skipped_reason="recently_synced")
        return sync_user(user.id)

    @app.get("/notifications", response_model=list[Notification])
    def notifications(db: KharchaStore = Depends(user_store)) -> list[Notification]:
        return db.list_notifications()

    @app.post("/notifications/read")
    def notifications_read(notification_id: int | None = None, db: KharchaStore = Depends(user_store)) -> dict[str, str]:
        db.mark_notifications_read(notification_id)
        return {"status": "ok"}

    # ------------------------------------------------------------------ data
    @app.post("/ingest/paste", response_model=BatchIngestResponse)
    def ingest_paste(payload: PasteIngestRequest, db: KharchaStore = Depends(user_store)) -> BatchIngestResponse:
        result = _batch(ingest_pasted_text(payload.raw_text, db, received_at=payload.received_at))
        if result.created:
            run_watcher(db)
        return result

    @app.post("/ingest/csv", response_model=BatchIngestResponse)
    async def ingest_csv(file: UploadFile = File(...), db: KharchaStore = Depends(user_store)) -> BatchIngestResponse:
        data = await file.read()
        if len(data) > 5_000_000:
            raise HTTPException(status_code=413, detail="CSV too large (max 5 MB)")
        result = _batch(ingest_csv_bytes(data, db))
        if result.created:
            run_watcher(db)
        return result

    @app.post("/seed")
    def seed(force: bool = False, db: KharchaStore = Depends(user_store)) -> dict[str, int]:
        result = seed_demo_data(db, force=force)
        run_watcher(db)
        return result

    @app.get("/transactions", response_model=list[TransactionRecord])
    def get_transactions(
        month: str | None = Query(default=None),
        category: str | None = Query(default=None),
        bucket: str | None = Query(default=None),
        direction: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=500, le=2000),
        db: KharchaStore = Depends(user_store),
    ) -> list[TransactionRecord]:
        return db.list_transactions(month=month, category=category, bucket=bucket, direction=direction, q=q, limit=limit)

    @app.patch("/transactions/{txn_id}/category", response_model=TransactionRecord)
    def patch_category(
        txn_id: int,
        payload: CategoryUpdateRequest,
        db: KharchaStore = Depends(user_store),
    ) -> TransactionRecord:
        if payload.category not in CATEGORY_BUCKETS:
            raise HTTPException(status_code=400, detail=f"Unknown category: {payload.category}")
        updated = db.update_transaction_category(txn_id, payload.category, remember_merchant=payload.remember_merchant)
        if updated is None:
            raise HTTPException(status_code=404, detail="Transaction not found")
        return updated

    @app.get("/analytics", response_model=AnalyticsSummary)
    def get_analytics(month: str | None = Query(default=None), db: KharchaStore = Depends(user_store)) -> AnalyticsSummary:
        return compute_analytics(db.list_transactions(limit=2000), month=month)

    @app.get("/insights", response_model=InsightsResponse)
    def get_insights(month: str | None = Query(default=None), db: KharchaStore = Depends(user_store)) -> InsightsResponse:
        return generate_insights(db, month=month)

    @app.post("/coach/ask", response_model=CoachAnswer)
    def coach_ask(payload: CoachAskRequest, user: User = Depends(current_user)) -> CoachAnswer:
        if not coach_limiter.hit(user.id):
            raise HTTPException(status_code=429, detail="Daily coach limit reached. Try again tomorrow.")
        question = payload.question.strip()[:500]
        if not question:
            raise HTTPException(status_code=400, detail="Ask a question")
        return answer_coach_question(question, KharchaStore(database, user_id=user.id), month=payload.month)

    @app.get("/eval", response_model=EvalReport)
    def eval_endpoint(_: User = Depends(current_user)) -> EvalReport:
        return run_eval(use_llm=False)

    return app


SessionResponse.model_rebuild()
app = create_app()
