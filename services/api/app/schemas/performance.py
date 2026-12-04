import uuid
from datetime import datetime

from pydantic import BaseModel

from app.schemas.analysis import ChartPayload
from app.schemas.prediction import PredictionResponse


class MetricSummary(BaseModel):
    count: int
    brier: float | None
    base_rate_brier: float | None
    beats_base_rate: bool | None
    log_loss: float | None
    directional_accuracy: float | None
    ece: float | None


class ReliabilityBinOut(BaseModel):
    lower: float
    upper: float
    count: int
    mean_confidence: float | None
    accuracy: float | None


class SliceRow(BaseModel):
    key: str
    summary: MetricSummary


class ModelOption(BaseModel):
    id: uuid.UUID
    label: str


class PerformanceResponse(BaseModel):
    overall: MetricSummary
    reliability: list[ReliabilityBinOut]
    slices: dict[str, list[SliceRow]]
    models: list[ModelOption]
    pending_grading: int


class EvaluationOut(BaseModel):
    actual_outcome: str
    actual_numeric_value: float | None
    is_directional_correct: bool | None
    brier_score: float | None
    log_loss: float | None
    mae: float | None
    evaluated_at: datetime


class FixtureScore(BaseModel):
    home: str
    away: str
    status: str
    home_score_ft: int | None
    away_score_ft: int | None
    kickoff_at: datetime


class ReplayResponse(BaseModel):
    """A past prediction exactly as it was issued, plus what happened afterwards."""

    prediction: PredictionResponse
    evaluation: EvaluationOut | None
    chart: ChartPayload | None
    issued_at: datetime
    fixture: FixtureScore | None = None
