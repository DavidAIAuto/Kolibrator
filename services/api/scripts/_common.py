"""Shared helpers for offline backfill + training scripts."""

import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Instrument
from app.db.repositories import market as mrepo
from app.providers.base import ProviderError, ProviderUnavailable
from app.services import providers as P


def version_tag() -> str:
    return datetime.now(UTC).strftime("%Y%m%d%H%M%S")


def fail(msg: str) -> None:
    print(f"✗ {msg}", file=sys.stderr)
    raise SystemExit(1)


async def backfill_bars(
    session: AsyncSession, inst: Instrument, timeframe: str, bars: int = 5000, max_wait_s: int = 600
) -> int:
    """Pull up to `bars` real bars from Twelve Data into market_ohlcv, waiting politely on
    the local rate limiter (free plan = 8 req/min)."""
    symbol = await mrepo.external_id(session, inst.id, "twelvedata") or inst.symbol
    waited = 0
    while True:
        try:
            bundle = await P.twelvedata().get_ohlcv(symbol, timeframe, bars)
            n = await mrepo.upsert_ohlcv(session, inst.id, bundle)
            await session.commit()
            return n
        except ProviderUnavailable as exc:
            # Wait out both our own limiter and an open circuit breaker (it closes after
            # 120 s) rather than skipping the symbol: one 429 would otherwise blank every
            # symbol fetched during the cool-down.
            transient = "rate limit" in str(exc) or "circuit open" in str(exc)
            if transient and waited < max_wait_s:
                await asyncio.sleep(8)
                waited += 8
                continue
            print(f"  ! {inst.symbol} {timeframe}: {exc}")
            return 0
        except ProviderError as exc:
            print(f"  ! {inst.symbol} {timeframe}: {exc}")
            return 0


def report(validation: dict[str, object]) -> None:
    keys = (
        "brier",
        "base_rate_brier",
        "raw_brier",
        "log_loss",
        "ece",
        "directional_accuracy",
        "sample_size",
        "train_rows",
    )
    for k in keys:
        if k in validation:
            v = validation[k]
            print(f"    {k:22s} {v:.4f}" if isinstance(v, float) else f"    {k:22s} {v}")
    brier, base = validation.get("brier"), validation.get("base_rate_brier")
    if isinstance(brier, float) and isinstance(base, float) and brier >= base:
        print(
            "  ⚠ calibrated Brier does not beat the base-rate forecast: this horizon has no "
            "measurable edge, so its calls will mostly show as low-confidence slight leans."
        )
