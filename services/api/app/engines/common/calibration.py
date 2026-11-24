"""Probability calibration: per-class isotonic (one-vs-rest, renormalised) and Platt.

Fitted only on out-of-sample (walk-forward) predictions; never on training-fold output.
"""

from dataclasses import dataclass, field

import numpy as np
from numpy.typing import ArrayLike, NDArray
from sklearn.isotonic import IsotonicRegression
from sklearn.linear_model import LogisticRegression

PROB_FLOOR = 1e-4


def normalize_rows(p: NDArray[np.float64]) -> NDArray[np.float64]:
    p = np.clip(p, PROB_FLOOR, None)
    out: NDArray[np.float64] = p / p.sum(axis=1, keepdims=True)
    return out


@dataclass
class MulticlassIsotonicCalibrator:
    n_classes: int
    models: list[IsotonicRegression] = field(default_factory=list)
    fitted: bool = False

    def fit(self, raw: ArrayLike, y: ArrayLike) -> "MulticlassIsotonicCalibrator":
        P = np.asarray(raw, dtype=float)
        labels = np.asarray(y, dtype=int)
        if P.shape[1] != self.n_classes:
            raise ValueError("probability matrix width != n_classes")
        self.models = []
        for k in range(self.n_classes):
            iso = IsotonicRegression(y_min=0.0, y_max=1.0, out_of_bounds="clip")
            iso.fit(P[:, k], (labels == k).astype(float))
            self.models.append(iso)
        self.fitted = True
        return self

    def transform(self, raw: ArrayLike) -> NDArray[np.float64]:
        P = np.atleast_2d(np.asarray(raw, dtype=float))
        if not self.fitted:
            return normalize_rows(P)
        cal = np.column_stack([m.predict(P[:, k]) for k, m in enumerate(self.models)])
        return normalize_rows(cal)


@dataclass
class PlattCalibrator:
    """Binary sigmoid calibration on the positive-class probability."""

    model: LogisticRegression | None = None

    def fit(self, p_pos: ArrayLike, y: ArrayLike) -> "PlattCalibrator":
        x = _logit(np.asarray(p_pos, dtype=float)).reshape(-1, 1)
        self.model = LogisticRegression(C=1e6).fit(x, np.asarray(y, dtype=int))
        return self

    def transform(self, p_pos: ArrayLike) -> NDArray[np.float64]:
        p = np.asarray(p_pos, dtype=float)
        if self.model is None:
            return np.clip(p, PROB_FLOOR, 1 - PROB_FLOOR)
        out: NDArray[np.float64] = self.model.predict_proba(_logit(p).reshape(-1, 1))[:, 1]
        return np.clip(out, PROB_FLOOR, 1 - PROB_FLOOR)


def _logit(p: NDArray[np.float64]) -> NDArray[np.float64]:
    q = np.clip(p, 1e-6, 1 - 1e-6)
    out: NDArray[np.float64] = np.log(q / (1 - q))
    return out
