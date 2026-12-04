import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.exceptions import NotFoundError
from app.db.repositories import predictions as prepo
from app.db.session import get_db
from app.schemas.analysis import PredictionListItem
from app.schemas.prediction import PredictionResponse

router = APIRouter(prefix="/predictions", tags=["predictions"])
DB = Annotated[AsyncSession, Depends(get_db)]


@router.get("", response_model=list[PredictionListItem])
async def list_predictions(
    user: CurrentUser,
    db: DB,
    domain: Annotated[str | None, Query(pattern="^(FOREX|STOCK|SPORTS)$")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PredictionListItem]:
    rows = await prepo.list_predictions(
        db, user_id=user.id, domain=domain, limit=limit, offset=offset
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
        )
        for p in rows
    ]


@router.get("/{prediction_id}", response_model=PredictionResponse)
async def get_prediction(prediction_id: uuid.UUID, user: CurrentUser, db: DB) -> PredictionResponse:
    p = await prepo.get_prediction(db, prediction_id, user.id)
    if p is None:
        raise NotFoundError("Prediction not found")
    return prepo.to_response(p)
