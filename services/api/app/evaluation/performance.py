"""Live (out-of-sample) track record aggregated from graded predictions (Phase 3).

The base-rate Brier is the score of always forecasting each group's observed outcome
frequencies (group = domain + horizon). A model is only useful if it beats that.
"""

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from app.evaluation.metrics import ReliabilityBin, expected_calibration_error, reliability_bins


@dataclass(frozen=True)
class GradedRow:
    domain: str
    horizon: str
    model_label: str
    regime: str | None
    probabilities: Mapping[str, float]
    predicted_outcome: str
    actual_outcome: str
    brier_score: float | None
    log_loss: float | None
    correct: bool | None


@dataclass(frozen=True)
class Summary:
    count: int
    brier: float | None
    base_rate_brier: float | None
    log_loss: float | None
    directional_accuracy: float | None
    ece: float | None

    @property
    def beats_base_rate(self) -> bool | None:
        if self.brier is None or self.base_rate_brier is None:
            return None
        return self.brier < self.base_rate_brier


def _mean(xs: Iterable[float | None]) -> float | None:
    vals = [x for x in xs if x is not None and math.isfinite(x)]
    return float(np.mean(vals)) if vals else None


def _group(r: GradedRow) -> tuple[str, str]:
    return (r.domain, r.horizon)


def base_rate_scores(rows: Sequence[GradedRow]) -> list[float | None]:
    """Per-row Brier of the constant forecast = observed outcome frequencies in its group."""
    freq: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    for r in rows:
        freq[_group(r)][r.actual_outcome] += 1
    out: list[float | None] = []
    for r in rows:
        c = freq[_group(r)]
        n = sum(c.values())
        classes = set(r.probabilities) | set(c)
        if r.actual_outcome not in r.probabilities or n == 0:
            out.append(None)
            continue
        out.append(sum((c[k] / n - (1.0 if k == r.actual_outcome else 0.0)) ** 2 for k in classes))
    return out


def _confidence(r: GradedRow) -> float:
    return max((float(v) for v in r.probabilities.values()), default=0.0)


def summarize(rows: Sequence[GradedRow], base: Sequence[float | None] | None = None) -> Summary:
    if not rows:
        return Summary(0, None, None, None, None, None)
    base = base if base is not None else base_rate_scores(rows)
    scored = [r for r in rows if r.correct is not None]
    ece = (
        expected_calibration_error(
            [_confidence(r) for r in scored], [bool(r.correct) for r in scored]
        )
        if scored
        else None
    )
    return Summary(
        count=len(rows),
        brier=_mean(r.brier_score for r in rows),
        base_rate_brier=_mean(base),
        log_loss=_mean(r.log_loss for r in rows),
        directional_accuracy=_mean(float(bool(r.correct)) for r in scored) if scored else None,
        ece=ece if ece is None or math.isfinite(ece) else None,
    )


def reliability(rows: Sequence[GradedRow], n_bins: int = 10) -> list[ReliabilityBin]:
    scored = [r for r in rows if r.correct is not None]
    return reliability_bins(
        [_confidence(r) for r in scored], [bool(r.correct) for r in scored], n_bins
    )


SLICES: dict[str, Callable[[GradedRow], str | None]] = {
    "domain": lambda r: r.domain,
    "horizon": lambda r: f"{r.domain} · {r.horizon}",
    "model": lambda r: r.model_label,
    "regime": lambda r: r.regime,
}


def slices(rows: Sequence[GradedRow]) -> dict[str, list[tuple[str, Summary]]]:
    """Summaries per slice value. Base rates are computed once over all rows so a slice is
    compared against the same reference the overall number uses."""
    base = base_rate_scores(rows)
    out: dict[str, list[tuple[str, Summary]]] = {}
    for dim, key in SLICES.items():
        buckets: dict[str, list[int]] = defaultdict(list)
        for i, r in enumerate(rows):
            k = key(r)
            if k:
                buckets[k].append(i)
        out[dim] = sorted(
            (
                (k, summarize([rows[i] for i in idx], [base[i] for i in idx]))
                for k, idx in buckets.items()
            ),
            key=lambda kv: -kv[1].count,
        )
    return out
