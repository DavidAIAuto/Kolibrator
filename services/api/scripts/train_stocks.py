"""Walk-forward train the stock technical-track models (1d / 1w / 1m) and register them.

uv run python -m scripts.train_stocks --backfill
"""

import argparse
import asyncio

import numpy as np
import pandas as pd

from app.db.repositories import market as mrepo
from app.db.session import SessionLocal, engine
from app.engines.common.registry import ModelArtifact, register_and_activate, save_artifact
from app.engines.common.walkforward import train_walk_forward
from app.engines.stocks import technicals as tc
from app.engines.stocks.engine import CLASSES, model_name_for
from app.services import universe
from app.services.data_sync import sync_fundamentals
from scripts._common import backfill_bars, report, version_tag

MIN_ROWS = 2000


async def main(horizons: list[str], backfill: bool, activate: bool) -> None:
    async with SessionLocal() as s:
        # Training basket = the core universe (≈60 large caps across sectors + ETFs); the
        # full listing is thousands of symbols, far beyond the free data plan.
        insts = await universe.core_instruments(s, "STOCK")
        # Load the benchmark directly (not via the core list, which skips inactive rows):
        # without it the market-relative features would silently be all missing.
        spy = await mrepo.get_instrument(s, "STOCK", universe.BENCHMARK)
        if spy is None:
            raise SystemExit(f"✗ benchmark {universe.BENCHMARK} is not in the database")
        if backfill:
            for inst in insts:
                print(f"  ↓ {inst.symbol} 1d: {await backfill_bars(s, inst, '1d')} bars")
                if inst.asset_class_tier == "US_EQUITY":
                    ok = await sync_fundamentals(s, inst)
                    print(f"  ↓ {inst.symbol} fundamentals: {'ok' if ok else 'unavailable'}")
        if backfill and spy not in insts:
            print(f"  ↓ {spy.symbol} 1d: {await backfill_bars(s, spy, '1d')} bars")
        spy_df = await mrepo.load_ohlcv(s, spy.id, "1d", limit=6000)
        if len(spy_df) < 400:
            raise SystemExit(f"✗ only {len(spy_df)} {spy.symbol} bars; run with --backfill")
        frames = {}
        for inst in insts:
            if inst.asset_class_tier != "US_EQUITY":
                continue
            df = await mrepo.load_ohlcv(s, inst.id, "1d", limit=6000)
            if len(df) >= 400:
                frames[inst.symbol] = df
        if not frames:
            print("✗ no stock history in the database (use --backfill)")
            return
        for horizon in horizons:
            parts = []
            for _sym, df in frames.items():
                df = tc.completed_daily(df, pd.Timestamp.now(tz="UTC"))
                X = tc.technical_features(df, spy_df)
                y = tc.direction_labels(df, horizon).reindex(X.index)
                keep = y.notna() & X["ema200_dist"].notna()
                parts.append(X[keep].assign(_label=y[keep]))
            joined = pd.concat(parts).sort_index(kind="stable")
            y_all = joined.pop("_label")
            print(f"\n▶ STOCK {horizon}: {len(frames)} symbols, {len(joined)} rows")
            if len(joined) < MIN_ROWS:
                print(f"  ✗ below {MIN_ROWS} rows; not training")
                continue
            h = tc.HORIZON_BARS[horizon]
            wf = train_walk_forward(
                joined,
                y_all.to_numpy(dtype=np.int64),
                CLASSES,
                n_splits=5,
                gap=(h + 1) * len(frames),
            )
            art = ModelArtifact(
                "STOCK",
                model_name_for(horizon),
                version_tag(),
                wf.feature_names,
                {"model": wf.model, "calibrator": wf.calibrator},
                wf.validation,
            )
            report(wf.validation)
            path = save_artifact(art)
            if activate:
                mid = await register_and_activate(s, art, path)
                await s.commit()
                print(f"  ✓ registered + activated {art.model_name}@{art.version} ({mid})")
    await engine.dispose()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--horizons", nargs="+", default=["1d", "1w", "1m"], choices=list(tc.HORIZON_BARS)
    )
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--no-activate", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.horizons, a.backfill, not a.no_activate))
