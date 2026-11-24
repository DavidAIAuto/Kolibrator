"""Scoring rules shared by training validation, calibration reporting and the grader.

Brier convention (spec §10.1, standardised across all dashboards): multi-class SUM form
    BS = Σ_k (p_k - y_k)²  ∈ [0, 2]
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray

EPS = 1e-15


def brier_multiclass(probs: Mapping[str, float], outcome: str) -> float:
    if outcome not in probs:
        raise ValueError(f"outcome {outcome!r} not in probability keys {list(probs)}")
    return float(sum((p - (1.0 if k == outcome else 0.0)) ** 2 for k, p in probs.items()))


def log_loss(probs: Mapping[str, float], outcome: str) -> float:
    if outcome not in probs:
        raise ValueError(f"outcome {outcome!r} not in probability keys {list(probs)}")
    return float(-math.log(max(probs[outcome], EPS)))


def brier_matrix(p: ArrayLike, y: ArrayLike) -> float:
    """Mean multi-class (sum-form) Brier for an (N, K) probability matrix and int labels."""
    P = np.asarray(p, dtype=float)
    Y = np.eye(P.shape[1])[np.asarray(y, dtype=int)]
    return float(np.mean(np.sum((P - Y) ** 2, axis=1)))


def log_loss_matrix(p: ArrayLike, y: ArrayLike) -> float:
    P = np.asarray(p, dtype=float)
    idx = np.asarray(y, dtype=int)
    return float(-np.mean(np.log(np.clip(P[np.arange(len(idx)), idx], EPS, 1.0))))


@dataclass(frozen=True)
class ReliabilityBin:
    lower: float
    upper: float
    count: int
    mean_confidence: float | None
    accuracy: float | None


def reliability_bins(
    confidences: ArrayLike, correct: ArrayLike, n_bins: int = 10
) -> list[ReliabilityBin]:
    """Uniform bins [0,0.1), …, [0.9,1.0] on top-class confidence."""
    c = np.asarray(confidences, dtype=float)
    ok = np.asarray(correct, dtype=float)
    edges = np.linspace(0.0, 1.0, n_bins + 1)
    # np.digitize puts 1.0 in an overflow bin; clamp into the last bin.
    idx = np.clip(np.digitize(c, edges[1:-1], right=False), 0, n_bins - 1)
    out: list[ReliabilityBin] = []
    for b in range(n_bins):
        mask = idx == b
        n = int(mask.sum())
        out.append(
            ReliabilityBin(
                lower=float(edges[b]),
                upper=float(edges[b + 1]),
                count=n,
                mean_confidence=float(c[mask].mean()) if n else None,
                accuracy=float(ok[mask].mean()) if n else None,
            )
        )
    return out


def expected_calibration_error(
    confidences: ArrayLike, correct: ArrayLike, n_bins: int = 10
) -> float:
    c = np.asarray(confidences, dtype=float)
    if c.size == 0:
        return float("nan")
    total = c.size
    return float(
        sum(
            (b.count / total) * abs(b.accuracy - b.mean_confidence)
            for b in reliability_bins(c, correct, n_bins)
            if b.count and b.accuracy is not None and b.mean_confidence is not None
        )
    )


def ece_from_matrix(p: ArrayLike, y: ArrayLike, n_bins: int = 10) -> float:
    P = np.asarray(p, dtype=float)
    yy = np.asarray(y, dtype=int)
    return expected_calibration_error(P.max(axis=1), P.argmax(axis=1) == yy, n_bins)


def directional_accuracy(predicted: Sequence[str], actual: Sequence[str]) -> float:
    if not predicted:
        return float("nan")
    return float(np.mean([p == a for p, a in zip(predicted, actual, strict=True)]))


def mae(errors: ArrayLike) -> float:
    return float(np.mean(np.abs(np.asarray(errors, dtype=float))))


def rmse(errors: ArrayLike) -> float:
    e: NDArray[np.float64] = np.asarray(errors, dtype=float)
    return float(np.sqrt(np.mean(e**2)))


def clv_pct(odds_taken: float, closing_fair_odds: float) -> float:
    """Closing Line Value: (O_taken / O_closing_fair − 1) × 100."""
    if odds_taken <= 1.0 or closing_fair_odds <= 1.0:
        raise ValueError("decimal odds must be > 1.0")
    return (odds_taken / closing_fair_odds - 1.0) * 100.0
