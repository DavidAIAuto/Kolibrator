import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.prediction import PredictionEvidencePack, PredictionResponse


class ForexAnalyzeRequest(BaseModel):
    symbol: str = Field(examples=["EUR/USD"])
    horizon: Literal["15m", "1h", "4h", "1d", "1w"] = "1h"


class StockAnalyzeRequest(BaseModel):
    symbol: str = Field(examples=["AAPL"])
    horizon: Literal["1d", "1w", "1m"] = "1w"


class SportsAnalyzeRequest(BaseModel):
    fixture_id: uuid.UUID


class Candle(BaseModel):
    time: int  # unix seconds (UTC)
    open: float
    high: float
    low: float
    close: float


class ChartPayload(BaseModel):
    bars: list[Candle]


class AnalyzeResponse(BaseModel):
    """`prediction` is null only when no validated model is deployed: the engine still
    returns its deterministic analysis (structure, ranges, data quality) as an abstention,
    but there is no model to attribute a persisted prediction to."""

    persisted: bool
    prediction: PredictionResponse | None
    evidence_pack: PredictionEvidencePack
    predicted_outcome: str
    model_confidence_label: str
    expires_at: datetime
    chart: ChartPayload | None = None


class InstrumentOut(BaseModel):
    id: uuid.UUID
    domain: str
    symbol: str
    display_name: str
    asset_class_tier: str | None


class FixtureOut(BaseModel):
    id: uuid.UUID
    league: str
    league_name: str
    league_country: str | None = None
    league_priority: int = 3  # 1 = headline competition; lists sort on it
    home: str
    away: str
    kickoff_at: datetime
    status: str
    lineup_confirmed: bool


class PredictionListItem(BaseModel):
    id: uuid.UUID
    domain: str
    asset_label: str
    horizon: str
    market_type: str
    predicted_outcome: str
    top_probability: float | None
    model_confidence_score: float
    model_confidence_label: str
    data_quality_score: float
    abstained: bool
    freshness: str
    created_at: datetime
    expires_at: datetime
    # Filled once the prediction has been graded (Phase 3).
    actual_outcome: str | None = None
    is_correct: bool | None = None
    brier_score: float | None = None
