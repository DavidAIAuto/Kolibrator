"""ARQ worker: scheduled data sync (§10). Grading, alerts and paper-order jobs arrive in
Phases 3-5."""

from datetime import UTC, datetime
from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings

from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.db.repositories import market as mrepo
from app.db.session import SessionLocal
from app.services import data_sync as ds

log = get_logger(__name__)

# Core universe kept warm. Free Twelve Data plans allow 8 req/min: the token bucket
# throttles, and anything not fetched this run is picked up next run.
FX_TIMEFRAMES = ("1h", "4h", "1d")
STOCK_TIMEFRAMES = ("1d",)


async def sync_market_data(ctx: dict[str, Any]) -> dict[str, int]:
    done = 0
    async with SessionLocal() as s:
        for inst in await mrepo.list_instruments(s, "FOREX"):
            if inst.asset_class_tier != "MAJOR":
                continue
            for tf in FX_TIMEFRAMES:
                b = await ds.fetch_bars(s, inst, tf, limit=300)
                done += b.source == "twelvedata"
        now = datetime.now(UTC)
        if now.weekday() < 5 and 13 <= now.hour <= 22:  # US session (UTC), incl. post-close
            for inst in await mrepo.list_instruments(s, "STOCK"):
                b = await ds.fetch_bars(s, inst, "1d", limit=300)
                done += b.source == "twelvedata"
    log.info("sync_market_data", fetched=done)
    return {"fetched": done}


async def sync_sports_fixtures_and_odds(ctx: dict[str, Any]) -> dict[str, int]:
    fixtures = odds = 0
    season = ds.current_season(datetime.now(UTC).date())
    async with SessionLocal() as s:
        for lg in await mrepo.list_instruments(s, "SPORTS_LEAGUE"):
            fixtures += (await ds.sync_league(s, lg, [season]))["fixtures"]
            odds += await ds.sync_league_odds(s, lg)
    log.info("sync_sports", fixtures=fixtures, odds=odds)
    return {"fixtures": fixtures, "odds_rows": odds}


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging()
    ctx["settings"] = get_settings()


async def shutdown(ctx: dict[str, Any]) -> None:
    return None


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    functions: ClassVar[list[Any]] = [sync_market_data, sync_sports_fixtures_and_odds]
    cron_jobs: ClassVar[list[Any]] = [
        cron(sync_market_data, minute=set(range(0, 60, 5)), run_at_startup=False),
        cron(sync_sports_fixtures_and_odds, minute={0, 30}, run_at_startup=False),
    ]
    on_startup = startup
    on_shutdown = shutdown
