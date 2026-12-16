"""FastAPI backend for Kharcha."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from kharcha.agent.coach import (
    CoachAnswer,
    InsightsResponse,
    answer_coach_question,
    generate_insights,
)
from kharcha.analytics import AnalyticsSummary, compute_analytics
from kharcha.categorize import CATEGORIES, CATEGORY_BUCKETS
from kharcha.eval import EvalReport, run_eval
from kharcha.ingest.csv_import import ingest_csv_bytes, ingest_pasted_text
from kharcha.ingest.gmail import GmailSyncResult, sync_gmail_alerts
from kharcha.ingest.pipeline import ingest_alert
from kharcha.ingest.seed import seed_demo_data
from kharcha.llm import get_llm_provider
from kharcha.models import IngestOutcome, RawAlert, TransactionRecord
from kharcha.store import KharchaStore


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


def get_store() -> KharchaStore:
    return KharchaStore()


def verify_ingest_token(
    x_ingest_token: Optional[str] = Header(default=None),
    authorization: Optional[str] = Header(default=None),
) -> None:
    expected = os.getenv("KHARCHA_INGEST_TOKEN", "").strip()
    if not expected:
        return
    token = x_ingest_token
    if not token and authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    if token != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing ingest token")


def create_app(store: KharchaStore | None = None) -> FastAPI:
    app = FastAPI(
        title="Kharcha API",
        version="0.1.0",
        description="AI expense agent: bank/UPI alerts -> tagged transactions -> insights",
    )

    origins_env = os.getenv("KHARCHA_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    allow_origins = [o.strip() for o in origins_env.split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _store() -> KharchaStore:
        return store if store is not None else get_store()

    @app.get("/health")
    def health(db: KharchaStore = Depends(_store)) -> dict[str, object]:
        provider = get_llm_provider()
        return {
            "status": "ok",
            "transactions": db.count_transactions(),
            "ingest_stats": db.ingest_stats(),
            "llm_provider": provider.provider_name,
        }

    @app.get("/categories")
    def list_categories() -> list[dict[str, str]]:
        return [{"name": c, "bucket": CATEGORY_BUCKETS[c].value} for c in CATEGORIES]

    @app.post("/ingest", response_model=IngestOutcome, dependencies=[Depends(verify_ingest_token)])
    def ingest_one(payload: RawAlert, db: KharchaStore = Depends(_store)) -> IngestOutcome:
        return ingest_alert(payload, db)

    @app.post("/ingest/paste", response_model=BatchIngestResponse)
    def ingest_paste(payload: PasteIngestRequest, db: KharchaStore = Depends(_store)) -> BatchIngestResponse:
        outcomes = ingest_pasted_text(payload.raw_text, db, received_at=payload.received_at)
        return BatchIngestResponse(
            total=len(outcomes),
            created=sum(1 for o in outcomes if o.status == "created"),
            deduped=sum(1 for o in outcomes if o.status == "deduped"),
            ignored=sum(1 for o in outcomes if o.status == "ignored"),
            outcomes=outcomes,
        )

    @app.post("/ingest/csv", response_model=BatchIngestResponse)
    async def ingest_csv(file: UploadFile = File(...), db: KharchaStore = Depends(_store)) -> BatchIngestResponse:
        data = await file.read()
        outcomes = ingest_csv_bytes(data, db)
        return BatchIngestResponse(
            total=len(outcomes),
            created=sum(1 for o in outcomes if o.status == "created"),
            deduped=sum(1 for o in outcomes if o.status == "deduped"),
            ignored=sum(1 for o in outcomes if o.status == "ignored"),
            outcomes=outcomes,
        )

    @app.post("/ingest/gmail", response_model=GmailSyncResult)
    def ingest_gmail(max_results: int = 25, db: KharchaStore = Depends(_store)) -> GmailSyncResult:
        return sync_gmail_alerts(db, max_results=max_results)

    @app.post("/seed")
    def seed(force: bool = False, db: KharchaStore = Depends(_store)) -> dict[str, int]:
        return seed_demo_data(db, force=force)

    @app.get("/transactions", response_model=list[TransactionRecord])
    def get_transactions(
        month: str | None = Query(default=None),
        category: str | None = Query(default=None),
        bucket: str | None = Query(default=None),
        direction: str | None = Query(default=None),
        q: str | None = Query(default=None),
        limit: int = Query(default=500, le=2000),
        db: KharchaStore = Depends(_store),
    ) -> list[TransactionRecord]:
        return db.list_transactions(
            month=month,
            category=category,
            bucket=bucket,
            direction=direction,
            q=q,
            limit=limit,
        )

    @app.patch("/transactions/{txn_id}/category", response_model=TransactionRecord)
    def patch_category(
        txn_id: int,
        payload: CategoryUpdateRequest,
        db: KharchaStore = Depends(_store),
    ) -> TransactionRecord:
        if payload.category not in CATEGORY_BUCKETS:
            raise HTTPException(status_code=400, detail=f"Unknown category: {payload.category}")
        updated = db.update_transaction_category(
            txn_id,
            payload.category,
            remember_merchant=payload.remember_merchant,
        )
        if updated is None:
            raise HTTPException(status_code=404, detail="Transaction not found")
        return updated

    @app.get("/analytics", response_model=AnalyticsSummary)
    def get_analytics(
        month: str | None = Query(default=None),
        db: KharchaStore = Depends(_store),
    ) -> AnalyticsSummary:
        txns = db.list_transactions(limit=2000)
        return compute_analytics(txns, month=month)

    @app.get("/insights", response_model=InsightsResponse)
    def get_insights(
        month: str | None = Query(default=None),
        db: KharchaStore = Depends(_store),
    ) -> InsightsResponse:
        return generate_insights(db, month=month)

    @app.post("/coach/ask", response_model=CoachAnswer)
    def coach_ask(payload: CoachAskRequest, db: KharchaStore = Depends(_store)) -> CoachAnswer:
        return answer_coach_question(payload.question, db, month=payload.month)

    @app.get("/eval", response_model=EvalReport)
    def eval_endpoint() -> EvalReport:
        return run_eval()

    return app


app = create_app()
