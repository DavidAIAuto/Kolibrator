import uuid
from datetime import timedelta
from typing import Annotated

import pandas as pd
from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.exceptions import NotFoundError
from app.db.models import Instrument, SportsFixture
from app.db.repositories import evaluation as erepo
from app.db.repositories import market as mrepo
from app.db.repositories import predictions as prepo
from app.db.session import get_db
from app.engines.forex.features import TF_DELTA
from app.schemas.analysis import Candle, ChartPayload, PredictionListItem
from app.schemas.performance import EvaluationOut, FixtureScore, ReplayResponse
from app.schemas.prediction import PredictionResponse
from app.services.analysis import chart_bars
from app.services.grading import bar_timeframe

router = APIRouter(prefix="/predictions", tags=["predictions"])
DB = Annotated[AsyncSession, Depends(get_db)]

REPLAY_BARS_BEFORE = 120
REPLAY_BARS_AFTER = 30


@router.get("", response_model=list[PredictionListItem])
async def list_predictions(
    user: CurrentUser,
    db: DB,
    domain: Annotated[str | None, Query(pattern="^(FOREX|STOCK|SPORTS)$")] = None,
    graded: bool | None = None,
    correct: bool | None = None,
    include_abstained: bool = True,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PredictionListItem]:
    rows = await prepo.list_predictions(
        db,
        user_id=user.id,
        domain=domain,
        limit=limit,
        offset=offset,
        include_abstained=include_abstained,
        graded=graded,
        correct=correct,
    )
    return [
        PredictionListItem(
            id=p.id,
            domain=p.domain,
            asset_label=p.evidence_pack_json.get("asset_label", "?"),
            horizon=p.horizon,
            market_type=p.market_type,
            predicted_outcome=p.predicted_outcome,
            top_probability=max(p.probabilities_json.values()) if p.probabilities_json else None,
            model_confidence_score=p.model_confidence_score,
            model_confidence_label=p.model_confidence_label,
            data_quality_score=p.data_quality_score,
            abstained=p.abstained,
            freshness=p.data_freshness_status,
            created_at=p.created_at,
            expires_at=p.expires_at,
            actual_outcome=e.actual_outcome if e else None,
            is_correct=e.is_directional_correct if e else None,
            brier_score=e.brier_score if e else None,
        )
        for p, e in rows
    ]


@router.get("/{prediction_id}", response_model=PredictionResponse)
async def get_prediction(prediction_id: uuid.UUID, user: CurrentUser, db: DB) -> PredictionResponse:
    p = await prepo.get_prediction(db, prediction_id, user.id)
    if p is None:
        raise NotFoundError("Prediction not found")
    return prepo.to_response(p)


@router.get("/{prediction_id}/replay", response_model=ReplayResponse)
async def replay_prediction(prediction_id: uuid.UUID, user: CurrentUser, db: DB) -> ReplayResponse:
    """The stored prediction and evidence exactly as issued (nothing is recomputed), the
    grade if it has one, and the bars around it from the database (no provider calls)."""
    p = await prepo.get_prediction(db, prediction_id, user.id)
    if p is None:
        raise NotFoundError("Prediction not found")
    e = await erepo.get_evaluation(db, p.id)

    chart: ChartPayload | None = None
    tf = bar_timeframe(p)
    if tf is not None and p.instrument_id is not None:
        step = TF_DELTA.get(tf, pd.Timedelta(days=1))
        if p.domain == "STOCK":
            step = pd.Timedelta(days=1.5)  # calendar slack for weekends
        until = p.expires_at + timedelta(seconds=step.total_seconds() * REPLAY_BARS_AFTER)
        df = await mrepo.load_ohlcv(
            db, p.instrument_id, tf, limit=REPLAY_BARS_BEFORE + REPLAY_BARS_AFTER, until=until
        )
        if not df.empty:
            n = REPLAY_BARS_BEFORE + REPLAY_BARS_AFTER
            chart = ChartPayload(bars=[Candle(**b) for b in chart_bars(df, n)])

    fixture: FixtureScore | None = None
    if p.fixture_id is not None:
        fx = await db.get(SportsFixture, p.fixture_id)
        if fx is not None:
            home = await db.get(Instrument, fx.home_team_id)
            away = await db.get(Instrument, fx.away_team_id)
            fixture = FixtureScore(
                home=home.display_name if home else "?",
                away=away.display_name if away else "?",
                status=fx.status,
                home_score_ft=fx.home_score_ft,
                away_score_ft=fx.away_score_ft,
                kickoff_at=fx.kickoff_at,
            )

    return ReplayResponse(
        prediction=prepo.to_response(p),
        evaluation=(
            EvaluationOut(
                actual_outcome=e.actual_outcome,
                actual_numeric_value=e.actual_numeric_value,
                is_directional_correct=e.is_directional_correct,
                brier_score=e.brier_score,
                log_loss=e.log_loss,
                mae=e.mae,
                evaluated_at=e.evaluated_at,
            )
            if e
            else None
        ),
        chart=chart,
        issued_at=p.created_at,
        fixture=fixture,
    )
