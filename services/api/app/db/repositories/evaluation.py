"""Queries for grading predictions and for the performance dashboard (Phase 3)."""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ModelRegistry, Prediction, PredictionEvaluation
from app.evaluation.grader import Grade

# Predictions that still cannot be graded this long after expiry (delisted symbol, no
# bars, abandoned match) stop being retried.
GRADE_RETRY_WINDOW = timedelta(days=45)


async def due_for_grading(
    session: AsyncSession, now: datetime, limit: int = 300
) -> Sequence[Prediction]:
    q = (
        select(Prediction)
        .outerjoin(PredictionEvaluation, PredictionEvaluation.prediction_id == Prediction.id)
        .where(
            PredictionEvaluation.id.is_(None),
            Prediction.abstained.is_(False),
            Prediction.expires_at < now,
            Prediction.expires_at > now - GRADE_RETRY_WINDOW,
        )
        .order_by(Prediction.expires_at.desc())
        .limit(limit)
    )
    return (await session.execute(q)).scalars().all()


async def save_evaluation(
    session: AsyncSession, prediction_id: uuid.UUID, g: Grade
) -> PredictionEvaluation:
    row = PredictionEvaluation(
        prediction_id=prediction_id,
        actual_outcome=g.actual_outcome,
        actual_numeric_value=g.actual_numeric_value,
        is_directional_correct=g.is_directional_correct,
        brier_score=g.brier_score,
        log_loss=g.log_loss,
        mae=g.mae,
        rmse_component=g.rmse_component,
    )
    session.add(row)
    await session.flush()
    return row


async def get_evaluation(
    session: AsyncSession, prediction_id: uuid.UUID
) -> PredictionEvaluation | None:
    return (
        await session.execute(
            select(PredictionEvaluation).where(PredictionEvaluation.prediction_id == prediction_id)
        )
    ).scalar_one_or_none()


async def graded_predictions(
    session: AsyncSession,
    *,
    domain: str | None = None,
    horizon: str | None = None,
    model_id: uuid.UUID | None = None,
    since: datetime | None = None,
    limit: int = 20000,
) -> Sequence[tuple[Prediction, PredictionEvaluation, ModelRegistry]]:
    """Every graded prediction (all owners): only aggregates leave the API, never rows."""
    q = (
        select(Prediction, PredictionEvaluation, ModelRegistry)
        .join(PredictionEvaluation, PredictionEvaluation.prediction_id == Prediction.id)
        .join(ModelRegistry, ModelRegistry.id == Prediction.model_id)
        .where(Prediction.abstained.is_(False))
        .order_by(Prediction.created_at.desc())
        .limit(limit)
    )
    if domain:
        q = q.where(Prediction.domain == domain)
    if horizon:
        q = q.where(Prediction.horizon == horizon)
    if model_id:
        q = q.where(Prediction.model_id == model_id)
    if since:
        q = q.where(Prediction.created_at >= since)
    return [(p, e, m) for p, e, m in (await session.execute(q)).all()]


async def count_pending(session: AsyncSession, now: datetime) -> int:
    """Expired, non-abstained predictions still waiting for their outcome."""
    q = (
        select(func.count())
        .select_from(Prediction)
        .outerjoin(PredictionEvaluation, PredictionEvaluation.prediction_id == Prediction.id)
        .where(
            PredictionEvaluation.id.is_(None),
            Prediction.abstained.is_(False),
            Prediction.expires_at < now,
            Prediction.expires_at > now - GRADE_RETRY_WINDOW,
        )
    )
    return int((await session.execute(q)).scalar_one())
