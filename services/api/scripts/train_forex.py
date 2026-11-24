"""Walk-forward train + isotonic-calibrate the FX LightGBM models and register them.

    uv run python -m scripts.train_forex --horizons 1h 4h 1d --backfill

Pooled across pairs (features are ATR-normalised). Rows are time-sorted so folds are
chronological; the embargo gap spans all pairs at one timestamp.
"""

import argparse
import asyncio

import numpy as np
import pandas as pd

from app.db.repositories import market as mrepo
from app.db.session import SessionLocal, engine
from app.engines.common.registry import ModelArtifact, register_and_activate, save_artifact
from app.engines.common.walkforward import train_walk_forward
from app.engines.forex import features as F
from app.engines.forex.engine import completed_bars, model_name_for
from scripts._common import backfill_bars, fail, report, version_tag

MIN_ROWS = 3000


async def main(
    horizons: list[str], pairs: list[str] | None, backfill: bool, activate: bool
) -> None:
    async with SessionLocal() as s:
        insts = [
            i for i in await mrepo.list_instruments(s, "FOREX") if not pairs or i.symbol in pairs
        ]
        if not insts:
            fail("no FX instruments found (run scripts.seed_instruments first)")
        for horizon in horizons:
            tfs = F.MTF_CONTEXT[horizon]
            print(f"\n▶ FX {horizon}: {len(insts)} pairs, timeframes {tfs}")
            parts_X, parts_y = [], []
            for inst in insts:
                if backfill:
                    for tf in tfs:
                        n = await backfill_bars(s, inst, tf)
                        print(f"  ↓ {inst.symbol} {tf}: {n} bars")
                frames = {tf: await mrepo.load_ohlcv(s, inst.id, tf, limit=6000) for tf in tfs}
                base = frames[horizon]
                if len(base) < 400:
                    print(f"  – {inst.symbol}: only {len(base)} {horizon} bars, skipped")
                    continue
                now = pd.Timestamp.now(tz="UTC")
                frames = {
                    tf: completed_bars(
                        df[["open", "high", "low", "close"]], tf, now.to_pydatetime()
                    )
                    for tf, df in frames.items()
                    if not df.empty
                }
                X = F.build_features(frames, horizon)
                y = F.make_labels(frames[horizon]).reindex(X.index)
                ok = y.notna() & X["ema200_dist"].notna()
                parts_X.append(X[ok])
                parts_y.append(y[ok])
            if not parts_X:
                print(f"  ✗ no usable data for {horizon}")
                continue
            joined = pd.concat(
                [x.assign(_label=yy) for x, yy in zip(parts_X, parts_y, strict=True)]
            ).sort_index(kind="stable")
            y_all = joined.pop("_label")
            X_all = joined
            if len(X_all) < MIN_ROWS:
                print(f"  ✗ {len(X_all)} rows < {MIN_ROWS} minimum; not training {horizon}")
                continue
            wf = train_walk_forward(
                X_all, y_all.to_numpy(dtype=np.int64), F.CLASSES, n_splits=5, gap=2 * len(parts_X)
            )
            art = ModelArtifact(
                "FOREX",
                model_name_for(horizon),
                version_tag(),
                wf.feature_names,
                {"model": wf.model, "calibrator": wf.calibrator},
                wf.validation,
            )
            print(f"  ✓ trained on {len(X_all)} rows; holdout metrics:")
            report(wf.validation)
            if wf.validation["brier"] >= wf.validation["base_rate_brier"]:
                print(
                    "  ⚠ calibrated Brier does not beat the base-rate forecast; the engine will "
                    "mostly abstain via the separation threshold, which is the honest outcome."
                )
            path = save_artifact(art)
            if activate:
                mid = await register_and_activate(s, art, path)
                await s.commit()
                print(f"  ✓ registered + activated {art.model_name}@{art.version} ({mid})")
    await engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--horizons", nargs="+", default=["1h", "4h", "1d"], choices=list(F.MTF_CONTEXT)
    )
    ap.add_argument("--pairs", nargs="*", default=None)
    ap.add_argument("--backfill", action="store_true", help="fetch history from Twelve Data first")
    ap.add_argument("--no-activate", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.horizons, a.pairs, a.backfill, not a.no_activate))
