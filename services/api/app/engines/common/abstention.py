"""Deterministic data-quality score, model-confidence score and abstention gate (§7.1)."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import numpy as np

from app.schemas.prediction import ConfidenceLabel, FreshnessStatus

INTRADAY_HORIZONS = frozenset({"15m", "1h", "4h"})
SHORT_INTRADAY_HORIZONS = frozenset({"15m", "1h"})
MIN_DATA_QUALITY = 0.65


# ------------------------------------------------------------------ data quality (Q)
@dataclass(frozen=True)
class DataQuality:
    score: float
    deductions: list[str] = field(default_factory=list)


def data_quality_score(
    primary_freshness: FreshnessStatus, horizon: str, missing_groups: Sequence[str]
) -> DataQuality:
    q = 1.0
    notes: list[str] = []
    if primary_freshness in (FreshnessStatus.STALE, FreshnessStatus.UNAVAILABLE):
        q -= 0.40
        notes.append(f"primary feed {primary_freshness.value} (-0.40)")
    elif primary_freshness == FreshnessStatus.DELAYED_15M and horizon in INTRADAY_HORIZONS:
        q -= 0.15
        notes.append("primary feed delayed 15m on intraday horizon (-0.15)")
    for g in missing_groups:
        q -= 0.10
        notes.append(f"missing {g} (-0.10)")
    return DataQuality(score=round(max(0.0, min(1.0, q)), 4), deductions=notes)


# ------------------------------------------------------------------ model confidence (C)
def normalized_entropy(probs: Mapping[str, float]) -> float:
    p = np.array([v for v in probs.values() if v > 0], dtype=float)
    k = len(probs)
    if k <= 1:
        return 0.0
    return float(-(p * np.log(p)).sum() / math.log(k))


def ensemble_disagreement(sub_models: Sequence[Mapping[str, float]]) -> float:
    """Mean across classes of the std-dev of sub-model probabilities."""
    if len(sub_models) < 2:
        return 0.0
    keys = list(sub_models[0])
    mat = np.array([[m.get(k, 0.0) for k in keys] for m in sub_models], dtype=float)
    return float(mat.std(axis=0).mean())


@dataclass(frozen=True)
class Confidence:
    score: float
    label: ConfidenceLabel
    components: dict[str, float]


def confidence_label(score: float) -> ConfidenceLabel:
    if score < 40:
        return ConfidenceLabel.LOW
    if score <= 70:
        return ConfidenceLabel.MODERATE
    return ConfidenceLabel.HIGH


def model_confidence(
    final_probs: Mapping[str, float],
    sub_models: Sequence[Mapping[str, float]],
    *,
    event_penalty: float = 0.0,
    cap: float = 100.0,
) -> Confidence:
    """C = 100·(0.55·agreement + 0.45·sharpness) − event_penalty, clamped to [0, cap].

    agreement: 1 − min(1, disagreement / 0.25)   (0.25 std ≈ total disagreement)
    sharpness: 1 − normalised entropy of the final distribution (uniform → 0)
    """
    agreement = 1.0 - min(1.0, ensemble_disagreement(sub_models) / 0.25)
    sharpness = 1.0 - normalized_entropy(final_probs)
    raw = 100.0 * (0.55 * agreement + 0.45 * sharpness)
    score = round(max(0.0, min(cap, raw - event_penalty)), 2)
    return Confidence(
        score=score,
        label=confidence_label(score),
        components={
            "agreement": round(agreement, 4),
            "sharpness": round(sharpness, 4),
            "event_penalty": event_penalty,
            "cap": cap,
        },
    )


def event_risk_penalty(n_high_impact_events: int) -> float:
    """20 points for the first major binary catalyst in horizon, +7.5 each after, max 35."""
    if n_high_impact_events <= 0:
        return 0.0
    return min(35.0, 20.0 + 7.5 * (n_high_impact_events - 1))


# ------------------------------------------------------------------ abstention gate
@dataclass(frozen=True)
class AbstentionDecision:
    abstained: bool
    reason: str | None
    # The leading outcome is only marginally ahead: the forecast is still issued, but as a
    # low-confidence lean (see `weak_signal_confidence`) rather than withheld.
    weak_signal: bool = False


WEAK_SIGNAL_CONFIDENCE_CAP = 39.0  # top of the LOW band


def weak_signal_confidence(conf: "Confidence") -> "Confidence":
    score = min(conf.score, WEAK_SIGNAL_CONFIDENCE_CAP)
    return Confidence(
        score=score,
        label=confidence_label(score),
        components={**conf.components, "weak_signal_cap": WEAK_SIGNAL_CONFIDENCE_CAP},
    )


NO_EDGE_REASON = (
    "No proven edge yet: tested on past data it had never seen, this model was not more "
    "accurate than simply guessing the usual outcome, so it does not issue a forecast"
)


def beats_baseline(validation: Mapping[str, object] | None) -> bool:
    """True if the model's out-of-sample Brier score is better than the base-rate forecast.
    Unknown (no validation figures) counts as not proven."""
    if not validation:
        return False
    brier, base = validation.get("brier"), validation.get("base_rate_brier")
    return isinstance(brier, int | float) and isinstance(base, int | float) and brier < base


def edge_block(validation: Mapping[str, object] | None) -> str | None:
    """Abstention reason for a deployed model with no proven out-of-sample edge, else None.
    A model that cannot beat the base rate would only repeat it (e.g. every stock at "up
    54.6%", which is just how often stocks rise), so it must not issue directional calls."""
    return None if beats_baseline(validation) else NO_EDGE_REASON


def weak_signal_note(probs: Mapping[str, float]) -> str:
    top = max(probs, key=lambda k: probs[k])
    return (
        f"Weak signal: {top} leads at only {probs[top]:.0%}, so this is a slight lean, "
        "not a strong call"
    )


def fx_separation_ok(probs: Mapping[str, float]) -> bool:
    return (
        max(probs.get("UP", 0.0), probs.get("DOWN", 0.0)) >= 0.54 or probs.get("RANGE", 0.0) >= 0.55
    )


def binary_separation_ok(probs: Mapping[str, float], threshold: float = 0.54) -> bool:
    return max(probs.values()) >= threshold


def evaluate_abstention(
    *,
    data_quality: float,
    horizon: str,
    probs: Mapping[str, float] | None,
    imminent_binary_event: str | None = None,
    separation_ok: bool = True,
    extra_block: str | None = None,
) -> AbstentionDecision:
    """Rules are checked in priority order; first hit wins. Abstention is reserved for real
    blockers (no model, poor data, an imminent binary event, no distribution); a weak but
    valid signal is issued as a low-confidence lean.

    `imminent_binary_event` = name of a high-impact event within 2h (only gates 15m/1h).
    `extra_block` = engine-specific hard stop (e.g. no validated model deployed).
    """
    if extra_block:
        return AbstentionDecision(True, extra_block)
    if data_quality < MIN_DATA_QUALITY:
        return AbstentionDecision(
            True, f"Data quality {data_quality:.2f} below minimum {MIN_DATA_QUALITY:.2f}"
        )
    if imminent_binary_event and horizon in SHORT_INTRADAY_HORIZONS:
        return AbstentionDecision(
            True, f"High-impact binary event within 2h: {imminent_binary_event}"
        )
    if probs is None:
        return AbstentionDecision(True, "No probability distribution available")
    if not separation_ok:
        return AbstentionDecision(False, None, weak_signal=True)
    return AbstentionDecision(False, None)
