"""Shared domain contracts (TECH_SPEC §6). Engines, DB mappers, AI verifier and the
generated TypeScript client all share these exact shapes."""

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class Domain(StrEnum):
    FOREX = "FOREX"
    STOCK = "STOCK"
    SPORTS = "SPORTS"


class FreshnessStatus(StrEnum):
    LIVE = "LIVE"
    DELAYED_15M = "DELAYED_15M"
    EOD = "EOD"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"


class ConfidenceLabel(StrEnum):
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"


class HistoricalAccuracyRef(BaseModel):
    model_version: str
    sample_size: int
    brier_score: float | None = None
    log_loss: float | None = None
    directional_accuracy: float | None = None
    ece: float | None = None
    regime_note: str | None = None


class SignalDriver(BaseModel):
    feature_name: str
    value: float | str
    direction: Literal["BULLISH", "BEARISH", "HOME", "AWAY", "OVER", "UNDER", "NEUTRAL"]
    weight: float = Field(ge=0.0, le=1.0)
    note: str


class PredictionEvidencePack(BaseModel):
    """Immutable read-only payload passed to the LLM and stored in DB."""

    domain: Domain
    asset_label: str
    as_of_timestamp: datetime
    horizon: str
    freshness: FreshnessStatus
    provider_timestamps: dict[str, datetime]
    missing_fields: list[str]
    probabilities: dict[str, float]
    model_confidence_score: float
    data_quality_score: float
    abstained: bool
    abstention_reason: str | None = None
    top_drivers: list[SignalDriver]
    conflicting_signals: list[str]
    invalidation_criteria: list[str]
    domain_metrics: dict[str, Any]
    upcoming_catalysts: list[dict[str, Any]]
    news_headlines: list[dict[str, Any]]

    @model_validator(mode="after")
    def check_probabilities_sum(self) -> "PredictionEvidencePack":
        if not self.abstained and self.probabilities:
            total = sum(self.probabilities.values())
            if abs(total - 1.0) > 0.01:
                raise ValueError(f"Probabilities must sum to 1.0, got {total}")
        return self


class AIExplanation(BaseModel):
    executive_summary: str
    supporting_drivers: list[str]
    conflicting_signals: list[str]
    data_limitations: list[str]
    invalidation_triggers: list[str]
    disclaimer: str = (
        "Probabilistic analytical output for decision support and simulation only. "
        "Not financial, investment, or betting advice."
    )


class PredictionResponse(BaseModel):
    id: UUID
    domain: Domain
    horizon: str
    market_type: str
    predicted_outcome: str
    probabilities: dict[str, float]
    expected_range: dict[str, float] | None = None
    model_confidence_score: float = Field(ge=0.0, le=100.0)
    model_confidence_label: ConfidenceLabel
    data_quality_score: float = Field(ge=0.0, le=1.0)
    historical_accuracy: HistoricalAccuracyRef
    abstained: bool
    abstention_reason: str | None = None
    freshness: FreshnessStatus
    evidence_pack: PredictionEvidencePack
    ai_explanation: AIExplanation | None = None
    created_at: datetime
    expires_at: datetime
