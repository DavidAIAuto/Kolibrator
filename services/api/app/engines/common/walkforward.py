"""Walk-forward LightGBM training with out-of-fold isotonic calibration.

Validation protocol (no leakage, no in-sample calibration):
  1. Expanding-window folds with an embargo `gap` ≥ label horizon between train and test.
  2. Raw out-of-fold (OOF) probabilities collected for every test fold.
  3. Reported metrics: calibrator fit on OOF of folds 1..S-1, scored on fold S (unseen).
  4. Deployed calibrator: refit on all OOF; deployed model: refit on all data.
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
from numpy.typing import NDArray

from app.engines.common.calibration import MulticlassIsotonicCalibrator
from app.evaluation.metrics import brier_matrix, ece_from_matrix, log_loss_matrix

DEFAULT_LGBM_PARAMS: dict[str, Any] = {
    "n_estimators": 300,
    "learning_rate": 0.03,
    "num_leaves": 15,
    "min_child_samples": 50,
    "subsample": 0.8,
    "subsample_freq": 1,
    "colsample_bytree": 0.8,
    "reg_lambda": 1.0,
    "verbose": -1,
    "n_jobs": 2,
}


def walk_forward_splits(
    n: int, n_splits: int = 5, gap: int = 1, min_train_frac: float = 0.4
) -> Iterator[tuple[NDArray[np.int64], NDArray[np.int64]]]:
    """Expanding window: train=[0, start-gap), test=[start, start+fold)."""
    start0 = int(n * min_train_frac)
    fold = (n - start0) // n_splits
    if fold < 20:
        raise ValueError(f"not enough rows ({n}) for {n_splits} walk-forward folds")
    for s in range(n_splits):
        start = start0 + s * fold
        stop = n if s == n_splits - 1 else start + fold
        train_end = max(0, start - gap)
        yield np.arange(0, train_end), np.arange(start, stop)


@dataclass
class WalkForwardResult:
    model: lgb.LGBMClassifier
    calibrator: MulticlassIsotonicCalibrator
    feature_names: list[str]
    classes: list[str]
    validation: dict[str, Any] = field(default_factory=dict)


def train_walk_forward(
    X: pd.DataFrame,
    y: NDArray[np.int64],
    classes: list[str],
    *,
    n_splits: int = 5,
    gap: int = 1,
    params: dict[str, Any] | None = None,
) -> WalkForwardResult:
    if len(X) != len(y):
        raise ValueError("X / y length mismatch")
    p = {**DEFAULT_LGBM_PARAMS, **(params or {})}
    k = len(classes)
    fold_raw: list[NDArray[np.float64]] = []
    fold_y: list[NDArray[np.int64]] = []
    for tr, te in walk_forward_splits(len(X), n_splits, gap):
        m = lgb.LGBMClassifier(**p)
        m.fit(X.iloc[tr], y[tr])
        raw = _full_proba(m, X.iloc[te], k)
        fold_raw.append(raw)
        fold_y.append(y[te])

    # Honest validation: calibrate on folds 1..S-1, score fold S.
    cal_hold = MulticlassIsotonicCalibrator(k).fit(
        np.vstack(fold_raw[:-1]), np.concatenate(fold_y[:-1])
    )
    p_last = cal_hold.transform(fold_raw[-1])
    y_last = fold_y[-1]
    raw_last = fold_raw[-1]
    validation = {
        "brier": brier_matrix(p_last, y_last),
        "log_loss": log_loss_matrix(p_last, y_last),
        "ece": ece_from_matrix(p_last, y_last),
        "directional_accuracy": float(np.mean(p_last.argmax(axis=1) == y_last)),
        "raw_brier": brier_matrix(raw_last, y_last),
        "sample_size": len(y_last),
        "train_rows": len(X),
        "class_balance": {c: float(np.mean(y == i)) for i, c in enumerate(classes)},
        "base_rate_brier": brier_matrix(
            np.tile(np.bincount(y, minlength=k) / len(y), (len(y_last), 1)), y_last
        ),
    }

    calibrator = MulticlassIsotonicCalibrator(k).fit(np.vstack(fold_raw), np.concatenate(fold_y))
    final = lgb.LGBMClassifier(**p)
    final.fit(X, y)
    return WalkForwardResult(final, calibrator, list(X.columns), classes, validation)


def _full_proba(m: lgb.LGBMClassifier, X: pd.DataFrame, k: int) -> NDArray[np.float64]:
    """predict_proba padded to all k classes (a fold may miss a class in training)."""
    raw = np.asarray(m.predict_proba(X), dtype=float)
    out = np.zeros((len(X), k))
    for j, c in enumerate(m.classes_):
        out[:, int(c)] = raw[:, j]
    return out


def predict_calibrated(
    model: lgb.LGBMClassifier, calibrator: MulticlassIsotonicCalibrator, X: pd.DataFrame, k: int
) -> NDArray[np.float64]:
    return calibrator.transform(_full_proba(model, X, k))


def top_contributions(
    model: lgb.LGBMClassifier, X_row: pd.DataFrame, class_idx: int, k: int, top: int = 5
) -> list[tuple[str, float]]:
    """Per-feature SHAP contributions (LightGBM pred_contrib) toward `class_idx`."""
    contrib: NDArray[np.float64] = np.asarray(model.predict(X_row, pred_contrib=True), dtype=float)
    n_feat = X_row.shape[1]
    if k > 2:
        row = contrib.reshape(-1)[class_idx * (n_feat + 1) : (class_idx + 1) * (n_feat + 1)]
    else:
        row = contrib.reshape(-1)[: n_feat + 1]
        if class_idx == 0:
            row = -row
    pairs = list(zip(X_row.columns, row[:n_feat], strict=True))
    pairs.sort(key=lambda t: abs(t[1]), reverse=True)
    return [(name, float(v)) for name, v in pairs[:top]]
