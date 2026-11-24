"""Fit time-decayed Dixon-Coles per league, validate walk-forward by matchweek, register.

    uv run python -m scripts.train_sports --sync            # pull 2 seasons from API-Football
    uv run python -m scripts.train_sports --sync --stats    # + per-fixture xG (many API calls)

Validation: for each of the last N weeks, refit using only matches kicked off before that
week and score that week's results (1X2 Brier / log loss / ECE). No future leakage.
"""

import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import numpy as np

from app.db.repositories import market as mrepo
from app.db.repositories import sports as srepo
from app.db.session import SessionLocal, engine
from app.engines.common.registry import ModelArtifact, register_and_activate, save_artifact
from app.engines.sports import dixon_coles as dc
from app.engines.sports.engine import MODEL_NAME
from app.evaluation.metrics import brier_matrix, ece_from_matrix, log_loss_matrix
from app.services.data_sync import current_season, sync_league
from scripts._common import report, version_tag

LOOKBACK_DAYS = 730
OUTCOMES = ["HOME", "DRAW", "AWAY"]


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
        if len(train) < 150 or not test:
            continue
        p = dc.fit_dixon_coles(srepo.to_dc_matches(train, lo))
        for f, h, a in test:
            if not (p.has_team(h) and p.has_team(a)):
                continue
            x = dc.one_x_two(dc.score_matrix(*p.lambdas(h, a), p.rho))
            probs.append([x[o] for o in OUTCOMES])
            hg, ag = f.home_score_ft or 0, f.away_score_ft or 0
            ys.append(0 if hg > ag else 1 if hg == ag else 2)
    return probs, ys


async def main(sync: bool, stats: bool, weeks: int, activate: bool) -> None:
    now = datetime.now(UTC)
    params: dict[str, dc.DCParams] = {}
    all_p: list[list[float]] = []
    all_y: list[int] = []
    async with SessionLocal() as s:
        leagues = await mrepo.list_instruments(s, "SPORTS_LEAGUE")
        for lg in leagues:
            if sync:
                season = current_season(now.date())
                res = await sync_league(s, lg, [season - 2, season - 1, season], with_stats=stats)
                print(f"  ↓ {lg.symbol}: {res}")
            rows = await srepo.finished_matches(
                s, lg.id, before=now, since=now - timedelta(days=LOOKBACK_DAYS)
            )
            print(f"\n▶ {lg.symbol}: {len(rows)} finished matches in {LOOKBACK_DAYS}d")
            if len(rows) < 200:
                print("  ✗ insufficient history; league not fitted (engine will abstain)")
                continue
            p, y = walk_forward_eval(rows, weeks)
            all_p += p
            all_y += y
            if p:
                print(
                    f"    holdout brier {brier_matrix(np.array(p), np.array(y)):.4f} "
                    f"on {len(y)} matches"
                )
            fit = dc.fit_dixon_coles(srepo.to_dc_matches(rows, now))
            if not fit.converged:
                print("  ✗ optimiser did not converge; league skipped")
                continue
            params[lg.symbol] = fit
            print(f"  ✓ γ={fit.home_adv:.3f} ρ={fit.rho:.3f} teams={len(fit.teams)}")
        if not params:
            print("✗ no league could be fitted")
            return
        P, Y = np.array(all_p), np.array(all_y)
        validation: dict[str, Any] = {"sample_size": len(Y)}
        if len(Y):
            base = np.tile(np.bincount(Y, minlength=3) / len(Y), (len(Y), 1))
            validation |= {
                "brier": brier_matrix(P, Y),
                "log_loss": log_loss_matrix(P, Y),
                "ece": ece_from_matrix(P, Y),
                "directional_accuracy": float(np.mean(P.argmax(axis=1) == Y)),
                "base_rate_brier": brier_matrix(base, Y),
            }
        print("\nPooled walk-forward holdout:")
        report(validation)
        art = ModelArtifact("SPORTS", MODEL_NAME, version_tag(), [], {"params": params}, validation)
        path = save_artifact(art)
        if activate:
            mid = await register_and_activate(s, art, path)
            await s.commit()
            print(f"✓ registered + activated {MODEL_NAME}@{art.version} ({mid})")
    await engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true", help="pull fixtures/results from API-Football")
    ap.add_argument("--stats", action="store_true", help="also pull per-fixture stats incl. xG")
    ap.add_argument("--weeks", type=int, default=10, help="walk-forward evaluation weeks")
    ap.add_argument("--no-activate", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.sync, a.stats, a.weeks, not a.no_activate))
