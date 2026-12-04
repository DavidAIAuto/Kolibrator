"""Read-only tools exposed to the LLM in /api/v1/ai/chat (§8.2).

Tools only read engine outputs and stored data; none can create or alter predictions.
Inputs are validated with pydantic before execution (eager input streaming means the
API no longer validates them for us).
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Instrument,
    ModelRegistry,
    NewsDocument,
    Prediction,
    PredictionEvaluation,
    SportsFixture,
)
from app.db.repositories import market as mrepo
from app.db.repositories import predictions as prepo


class GetPredictionEvidence(BaseModel):
    prediction_id: uuid.UUID


class GetModelPerformance(BaseModel):
    domain: str = Field(pattern="^(FOREX|STOCK|SPORTS)$")
    horizon: str = Field(description="e.g. 1h, 4h, 1d, 1w, 1m")
    instrument_id: uuid.UUID | None = None

    @field_validator("horizon")
    @classmethod
    def _lowercase(cls, v: str) -> str:
        # Registry names and stored predictions use lowercase horizons (fx_lgbm_1d).
        return v.strip().lower()


class GetUpcomingCatalysts(BaseModel):
    instrument_id: uuid.UUID
    hours_ahead: int = Field(default=72, ge=1, le=24 * 14)


class SearchRecentNews(BaseModel):
    instrument_id: uuid.UUID
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=5, ge=1, le=10)


class ComparePredictions(BaseModel):
    prediction_ids: list[uuid.UUID] = Field(min_length=2, max_length=6)


def _schema(m: type[BaseModel]) -> dict[str, Any]:
    s = m.model_json_schema()
    s.pop("title", None)
    for p in s.get("properties", {}).values():
        p.pop("title", None)
    return s


TOOL_SPECS: list[tuple[str, str, type[BaseModel]]] = [
    (
        "get_prediction_evidence",
        "Fetch the immutable evidence pack and four metrics (probabilities, model confidence, "
        "data quality, historical accuracy) for one prediction id. Use this before discussing "
        "any specific prediction.",
        GetPredictionEvidence,
    ),
    (
        "get_model_performance",
        "Out-of-sample validation metrics (Brier, log loss, ECE, directional accuracy, sample "
        "size) of the active model for a domain/horizon, plus count of live graded predictions.",
        GetModelPerformance,
    ),
    (
        "get_upcoming_catalysts",
        "Scheduled catalysts for an instrument: high-impact economic events for FX pairs, "
        "kick-off for football fixtures.",
        GetUpcomingCatalysts,
    ),
    (
        "search_recent_news",
        "Search news ingested in the last 14 days for an instrument. Returns an empty list "
        "with a note when no news is stored.",
        SearchRecentNews,
    ),
    (
        "compare_predictions",
        "Side-by-side summary of 2-6 predictions (outcome, probabilities, confidence, quality).",
        ComparePredictions,
    ),
]


def anthropic_tools() -> list[dict[str, Any]]:
    return [
        {"name": n, "description": d, "input_schema": _schema(m), "eager_input_streaming": True}
        for n, d, m in TOOL_SPECS
    ]


def _summary(p: Prediction) -> dict[str, Any]:
    return {
        "prediction_id": str(p.id),
        "asset": p.evidence_pack_json.get("asset_label"),
        "domain": p.domain,
        "horizon": p.horizon,
        "market_type": p.market_type,
        "predicted_outcome": p.predicted_outcome,
        "probabilities": p.probabilities_json,
        "model_confidence_score": p.model_confidence_score,
        "model_confidence_label": p.model_confidence_label,
        "data_quality_score": p.data_quality_score,
        "historical_accuracy": p.historical_accuracy_ref,
        "abstained": p.abstained,
        "abstention_reason": p.abstention_reason,
        "freshness": p.data_freshness_status,
        "created_at": p.created_at.isoformat(),
        "expires_at": p.expires_at.isoformat(),
    }


async def get_prediction_evidence(
    s: AsyncSession, a: GetPredictionEvidence, user_id: uuid.UUID
) -> dict[str, Any]:
    p = await prepo.get_prediction(s, a.prediction_id, user_id)
    if p is None:
        return {"error": "prediction not found"}
    return {**_summary(p), "evidence_pack": p.evidence_pack_json}


async def get_model_performance(
    s: AsyncSession, a: GetModelPerformance, _user_id: uuid.UUID
) -> dict[str, Any]:
    prefix = {"FOREX": "fx_lgbm_", "STOCK": "stk_lgbm_", "SPORTS": "dixon_coles"}[a.domain]
    name = prefix + a.horizon if a.domain != "SPORTS" else prefix
    m = (
        await s.execute(
            select(ModelRegistry).where(
                ModelRegistry.domain == a.domain,
                ModelRegistry.model_name == name,
                ModelRegistry.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    q = (
        select(
            func.count(PredictionEvaluation.id),
            func.avg(PredictionEvaluation.brier_score),
            func.avg(PredictionEvaluation.log_loss),
        )
        .join(Prediction, Prediction.id == PredictionEvaluation.prediction_id)
        .where(Prediction.domain == a.domain, Prediction.horizon == a.horizon)
    )
    if a.instrument_id:
        q = q.where(Prediction.instrument_id == a.instrument_id)
    n, brier, ll = (await s.execute(q)).one()
    return {
        "active_model": None
        if m is None
        else {
            "name": m.model_name,
            "version": m.version,
            "validation_brier": m.validation_brier,
            "validation_log_loss": m.validation_log_loss,
            "validation_ece": m.validation_ece,
            "deployed_at": m.deployed_at.isoformat() if m.deployed_at else None,
        },
        "live_graded": {"count": int(n or 0), "mean_brier": brier, "mean_log_loss": ll},
        "brier_convention": "multi-class sum form, range 0-2 (lower is better)",
    }


async def get_upcoming_catalysts(
    s: AsyncSession, a: GetUpcomingCatalysts, _user_id: uuid.UUID
) -> list[dict[str, Any]]:
    inst = await s.get(Instrument, a.instrument_id)
    now = datetime.now(UTC)
    end = now + timedelta(hours=a.hours_ahead)
    if inst is None:
        fx = await s.get(SportsFixture, a.instrument_id)
        if fx and now <= fx.kickoff_at <= end:
            return [{"event": "Kick-off", "scheduled_at": fx.kickoff_at.isoformat()}]
        return []
    if inst.domain == "FOREX":
        md = inst.metadata_json
        rows = await mrepo.economic_events_between(
            s, [md.get("base_ccy", ""), md.get("quote_ccy", "")], now, end
        )
        return [
            {
                "event": e.event_name,
                "currency": e.currency,
                "impact": e.impact_level,
                "scheduled_at": e.scheduled_at.isoformat(),
                "forecast": e.forecast_val,
                "previous": e.previous_val,
            }
            for e in rows
        ]
    return []


async def search_recent_news(
    s: AsyncSession, a: SearchRecentNews, _user_id: uuid.UUID
) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=14)
    base = select(NewsDocument).where(
        NewsDocument.instrument_id == a.instrument_id, NewsDocument.published_at >= since
    )
    total = (await s.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    if not total:
        return {"results": [], "note": "No news documents ingested for this instrument in 14 days"}
    # pgvector cosine search requires a query embedding; until an embedding provider is
    # configured, fall back to keyword matching (reported to the model explicitly).
    rows = (
        (
            await s.execute(
                base.where(
                    NewsDocument.title.ilike(f"%{a.query}%")
                    | NewsDocument.summary.ilike(f"%{a.query}%")
                )
                .order_by(NewsDocument.published_at.desc())
                .limit(a.limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "method": "keyword",
        "results": [
            {
                "title": r.title,
                "source": r.source,
                "published_at": r.published_at.isoformat(),
                "summary": r.summary,
                "sentiment_score": r.sentiment_score,
                "url": r.url,
            }
            for r in rows
        ],
    }


async def compare_predictions(
    s: AsyncSession, a: ComparePredictions, user_id: uuid.UUID
) -> list[dict[str, Any]]:
    rows = (
        (
            await s.execute(
                select(Prediction).where(
                    Prediction.id.in_(a.prediction_ids), prepo.visible_to(user_id)
                )
            )
        )
        .scalars()
        .all()
    )
    return [_summary(p) for p in rows]


Handler = Callable[[AsyncSession, Any, uuid.UUID], Awaitable[Any]]
_HANDLERS: dict[str, tuple[type[BaseModel], Handler]] = {
    "get_prediction_evidence": (GetPredictionEvidence, get_prediction_evidence),
    "get_model_performance": (GetModelPerformance, get_model_performance),
    "get_upcoming_catalysts": (GetUpcomingCatalysts, get_upcoming_catalysts),
    "search_recent_news": (SearchRecentNews, search_recent_news),
    "compare_predictions": (ComparePredictions, compare_predictions),
}


async def execute_tool(
    session: AsyncSession, name: str, raw_input: Any, *, user_id: uuid.UUID
) -> tuple[str, bool]:
    """Returns (JSON result text, is_error). Tools only see predictions `user_id` may see."""
    if name not in _HANDLERS:
        return json.dumps({"error": f"unknown tool {name}"}), True
    model, fn = _HANDLERS[name]
    try:
        args = model.model_validate(raw_input)
    except ValidationError as exc:
        return json.dumps(
            {"error": "INVALID_INPUT", "detail": exc.errors(include_url=False)}, default=str
        ), True
    result = await fn(session, args, user_id)
    return json.dumps(result, default=str), False
