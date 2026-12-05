"""Prediction persistence and the DB → API contract mapping."""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Prediction, PredictionEvaluation
from app.engines.common.result import EngineResult
from app.schemas.prediction import (
    AIExplanation,
    ConfidenceLabel,
    Domain,
    FreshnessStatus,
    HistoricalAccuracyRef,
    PredictionEvidencePack,
    PredictionResponse,
)


async def save_prediction(
    session: AsyncSession,
    r: EngineResult,
    *,
    model_id: uuid.UUID,
    user_id: uuid.UUID | None,
    instrument_id: uuid.UUID | None = None,
    fixture_id: uuid.UUID | None = None,
) -> Prediction:
    pack = r.evidence_pack()
    row = Prediction(
        user_id=user_id,
        domain=r.domain.value,
        instrument_id=instrument_id,
        fixture_id=fixture_id,
        model_id=model_id,
        horizon=r.horizon,
        market_type=r.market_type,
        predicted_outcome=r.predicted_outcome,
        probabilities_json=r.probabilities,
        expected_range_json=r.expected_range,
        model_confidence_score=r.confidence.score,
        model_confidence_label=r.confidence.label.value,
        data_quality_score=r.data_quality.score,
        historical_accuracy_ref=r.historical_accuracy.model_dump(),
        abstained=r.abstention.abstained,
        abstention_reason=r.abstention.reason,
        data_freshness_status=r.freshness.value,
        evidence_pack_json=pack.model_dump(mode="json"),
        expires_at=r.expires_at,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


def to_response(p: Prediction) -> PredictionResponse:
    return PredictionResponse(
        id=p.id,
        domain=Domain(p.domain),
        horizon=p.horizon,
        market_type=p.market_type,
        predicted_outcome=p.predicted_outcome,
        probabilities=p.probabilities_json,
        expected_range=p.expected_range_json,
        model_confidence_score=p.model_confidence_score,
        model_confidence_label=ConfidenceLabel(p.model_confidence_label),
        data_quality_score=p.data_quality_score,
        historical_accuracy=HistoricalAccuracyRef.model_validate(p.historical_accuracy_ref),
        abstained=p.abstained,
        abstention_reason=p.abstention_reason,
        freshness=FreshnessStatus(p.data_freshness_status),
        evidence_pack=PredictionEvidencePack.model_validate(p.evidence_pack_json),
        ai_explanation=(
            AIExplanation.model_validate(p.ai_explanation_json) if p.ai_explanation_json else None
        ),
        created_at=p.created_at,
        expires_at=p.expires_at,
    )


def visible_to(user_id: uuid.UUID) -> ColumnElement[bool]:
    """A user sees their own predictions plus system ones (no owner, e.g. worker-made)."""
    return or_(Prediction.user_id == user_id, Prediction.user_id.is_(None))


async def get_prediction(
    session: AsyncSession, pid: uuid.UUID, user_id: uuid.UUID
) -> Prediction | None:
    return (
        await session.execute(select(Prediction).where(Prediction.id == pid, visible_to(user_id)))
    ).scalar_one_or_none()


async def list_predictions(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    domain: str | None = None,
    limit: int = 50,
    offset: int = 0,
    include_abstained: bool = True,
    graded: bool | None = None,
    correct: bool | None = None,
) -> Sequence[tuple[Prediction, PredictionEvaluation | None]]:
    """Visible predictions, newest first, each with its evaluation when graded."""
    q = (
        select(Prediction, PredictionEvaluation)
        .outerjoin(PredictionEvaluation, PredictionEvaluation.prediction_id == Prediction.id)
        .where(visible_to(user_id))
        .order_by(Prediction.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    if domain:
        q = q.where(Prediction.domain == domain)
    if not include_abstained:
        q = q.where(Prediction.abstained.is_(False))
    if graded is True:
        q = q.where(PredictionEvaluation.id.is_not(None))
    elif graded is False:
        q = q.where(PredictionEvaluation.id.is_(None))
    if correct is not None:
        q = q.where(PredictionEvaluation.is_directional_correct.is_(correct))
    return [(p, e) for p, e in (await session.execute(q)).all()]


async def set_explanation(session: AsyncSession, p: Prediction, expl: dict[str, Any]) -> None:
    p.ai_explanation_json = expl
    await session.flush()


async def latest_system_forecasts(
    session: AsyncSession, fixture_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Prediction]:
    """Newest system-made (ownerless) forecast per fixture, for the public live page: users'
    own forecasts are never exposed there."""
    if not fixture_ids:
        return {}
    q = (
        select(Prediction)
        .where(Prediction.fixture_id.in_(list(fixture_ids)), Prediction.user_id.is_(None))
        .distinct(Prediction.fixture_id)
        .order_by(Prediction.fixture_id, Prediction.created_at.desc())
    )
    rows = (await session.execute(q)).scalars().all()
    return {p.fixture_id: p for p in rows if p.fixture_id is not None}
