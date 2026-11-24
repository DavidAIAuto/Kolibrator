"""Engine-agnostic result → PredictionEvidencePack / HistoricalAccuracyRef mapping."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import pandas as pd

from app.engines.common.abstention import AbstentionDecision, Confidence, DataQuality
from app.engines.common.registry import ModelArtifact
from app.schemas.prediction import (
    Domain,
    FreshnessStatus,
    HistoricalAccuracyRef,
    PredictionEvidencePack,
    SignalDriver,
)


@dataclass
class EngineResult:
    domain: Domain
    asset_label: str
    horizon: str
    market_type: str
    as_of: datetime
    expires_at: datetime
    freshness: FreshnessStatus
    probabilities: dict[str, float]
    predicted_outcome: str
    confidence: Confidence
    data_quality: DataQuality
    abstention: AbstentionDecision
    historical_accuracy: HistoricalAccuracyRef
    provider_timestamps: dict[str, datetime] = field(default_factory=dict)
    missing_fields: list[str] = field(default_factory=list)
    expected_range: dict[str, float] | None = None
    top_drivers: list[SignalDriver] = field(default_factory=list)
    conflicting_signals: list[str] = field(default_factory=list)
    invalidation_criteria: list[str] = field(default_factory=list)
    domain_metrics: dict[str, Any] = field(default_factory=dict)
    upcoming_catalysts: list[dict[str, Any]] = field(default_factory=list)
    news_headlines: list[dict[str, Any]] = field(default_factory=list)
    sub_models: dict[str, dict[str, float]] = field(default_factory=dict)

    def evidence_pack(self) -> PredictionEvidencePack:
        return PredictionEvidencePack(
            domain=self.domain,
            asset_label=self.asset_label,
            as_of_timestamp=self.as_of,
            horizon=self.horizon,
            freshness=self.freshness,
            provider_timestamps=self.provider_timestamps,
            missing_fields=self.missing_fields,
            probabilities=self.probabilities,
            model_confidence_score=self.confidence.score,
            data_quality_score=self.data_quality.score,
            abstained=self.abstention.abstained,
            abstention_reason=self.abstention.reason,
            top_drivers=self.top_drivers,
            conflicting_signals=self.conflicting_signals,
            invalidation_criteria=self.invalidation_criteria,
            domain_metrics={
                **self.domain_metrics,
                "model_confidence_label": self.confidence.label.value,
                "confidence_components": self.confidence.components,
                "data_quality_deductions": self.data_quality.deductions,
                "expected_range": self.expected_range,
                "sub_model_probabilities": self.sub_models,
                "historical_accuracy": self.historical_accuracy.model_dump(),
            },
            upcoming_catalysts=self.upcoming_catalysts,
            news_headlines=self.news_headlines,
        )


def accuracy_ref(art: ModelArtifact | None, note: str | None = None) -> HistoricalAccuracyRef:
    if art is None:
        return HistoricalAccuracyRef(
            model_version="none", sample_size=0, regime_note="No validated model deployed"
        )
    v = art.validation
    return HistoricalAccuracyRef(
        model_version=f"{art.model_name}@{art.version}",
        sample_size=int(v.get("sample_size", 0)),
        brier_score=v.get("brier"),
        log_loss=v.get("log_loss"),
        directional_accuracy=v.get("directional_accuracy"),
        ece=v.get("ece"),
        regime_note=note or "Walk-forward out-of-sample holdout (final fold)",
    )


def shap_drivers(
    contribs: list[tuple[str, float]],
    x_row: pd.DataFrame,
    predicted: str,
    direction_fn: Callable[[str, float], Any],
) -> list[SignalDriver]:
    """Turn per-feature SHAP contributions into SignalDrivers with weights summing to 1."""
    total = sum(abs(v) for _, v in contribs) or 1.0
    out: list[SignalDriver] = []
    for name, val in contribs:
        raw = x_row[name].iloc[0]
        out.append(
            SignalDriver(
                feature_name=name,
                value=round(float(raw), 6) if pd.notna(raw) else "n/a",
                direction=direction_fn(predicted, val),
                weight=round(abs(val) / total, 4),
                note=f"SHAP contribution {val:+.4f} toward {predicted}",
            )
        )
    return out


def round_probs(p: dict[str, float], nd: int = 4) -> dict[str, float]:
    """Round while preserving Σ=1 (residual applied to the largest bucket)."""
    r = {k: round(v, nd) for k, v in p.items()}
    if r:
        top = max(r, key=lambda k: r[k])
        r[top] = round(r[top] + (1.0 - sum(r.values())), nd)
    return r
