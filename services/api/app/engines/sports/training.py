"""Fit time-decayed Dixon-Coles per league, validate walk-forward, register the artifact.

Shared by scripts/train_sports.py and the ARQ worker (daily refit as results arrive).
Validation: for each of the last N weeks, refit using only matches kicked off before that
week and score that week's results (1X2 Brier / log loss / ECE). No future leakage.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repositories import market as mrepo
from app.db.repositories import sports as srepo
from app.engines.common.registry import ModelArtifact, register_and_activate, save_artifact
from app.engines.sports import dixon_coles as dc
from app.engines.sports.engine import MODEL_NAME
from app.evaluation.metrics import brier_matrix, ece_from_matrix, log_loss_matrix

LOOKBACK_DAYS = 730
MIN_MATCHES = 150  # per league, to fit at all
OUTCOMES = ["HOME", "DRAW", "AWAY"]
Log = Callable[[str], None]


def walk_forward_eval(rows: list[Any], weeks: int) -> tuple[list[list[float]], list[int]]:
    if not rows:
        return [], []
    end = rows[-1][0].kickoff_at
    probs: list[list[float]] = []
    ys: list[int] = []
    for w in range(weeks, 0, -1):
        lo, hi = end - timedelta(weeks=w), end - timedelta(weeks=w - 1)
        train = [r for r in rows if r[0].kickoff_at < lo]
        test = [r for r in rows if lo <= r[0].kickoff_at < hi]
        if len(train) < MIN_MATCHES or not test:
            continue
        try:
            p = dc.fit_dixon_coles(srepo.to_dc_matches(train, lo))
        except ValueError:
            continue
        for f, h, a in test:
            if not (p.has_team(h) and p.has_team(a)):
                continue
            x = dc.one_x_two(dc.score_matrix(*p.lambdas(h, a), p.rho))
            probs.append([x[o] for o in OUTCOMES])
            hg, ag = f.home_score_ft or 0, f.away_score_ft or 0
            ys.append(0 if hg > ag else 1 if hg == ag else 2)
    return probs, ys


async def fit_and_register(
    s: AsyncSession, *, weeks: int, activate: bool, version: str, log: Log = print
) -> dict[str, Any] | None:
    """Fit every active league with enough history; returns the pooled validation."""
    now = datetime.now(UTC)
    params: dict[str, dc.DCParams] = {}
    all_p: list[list[float]] = []
    all_y: list[int] = []
    for lg in await mrepo.list_instruments(s, "SPORTS_LEAGUE"):
        if (lg.metadata_json or {}).get("family") == "oddsapi":
            # Cross-border cups (UCL, UEL, ...): no single league table to fit. Their
            # fixtures are forecast from the bookmaker consensus instead.
            log(f"  – {lg.symbol}: cup competition, consensus forecasts")
            continue
        rows = await srepo.finished_matches(
            s, lg.id, before=now, since=now - timedelta(days=LOOKBACK_DAYS)
        )
        if len(rows) < MIN_MATCHES:
            log(f"  – {lg.symbol}: {len(rows)} results, not enough to fit (consensus fallback)")
            continue
        # CPU-heavy fits run in a thread: the worker can share the API's process (one
        # machine on the free tier), and fitting on the event loop would freeze the API.
        p, y = await asyncio.to_thread(walk_forward_eval, rows, weeks)
        all_p += p
        all_y += y
        try:
            fit = await asyncio.to_thread(dc.fit_dixon_coles, srepo.to_dc_matches(rows, now))
        except ValueError as exc:
            log(f"  ✗ {lg.symbol}: {exc}")
            continue
        if not fit.converged:
            log(f"  ✗ {lg.symbol}: optimiser did not converge")
            continue
        params[lg.symbol] = fit
        held = (
            f", holdout Brier {brier_matrix(np.array(p), np.array(y)):.3f} (n={len(y)})"
            if p
            else ""
        )
        log(f"  ✓ {lg.symbol}: {len(rows)} results, {len(fit.teams)} teams rated{held}")
    if not params:
        log("✗ no league could be fitted")
        return None
    P, Y = np.array(all_p), np.array(all_y)
    validation: dict[str, Any] = {"sample_size": len(Y), "leagues": len(params)}
    if len(Y):
        base = np.tile(np.bincount(Y, minlength=3) / len(Y), (len(Y), 1))
        validation |= {
            "brier": brier_matrix(P, Y),
            "log_loss": log_loss_matrix(P, Y),
            "ece": ece_from_matrix(P, Y),
            "directional_accuracy": float(np.mean(P.argmax(axis=1) == Y)),
            "base_rate_brier": brier_matrix(base, Y),
        }
    art = ModelArtifact("SPORTS", MODEL_NAME, version, [], {"params": params}, validation)
    path = save_artifact(art)
    if activate:
        mid = await register_and_activate(s, art, path)
        await s.commit()
        log(f"✓ registered + activated {MODEL_NAME}@{version} ({mid})")
    return validation
