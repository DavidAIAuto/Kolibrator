"""ARQ worker: scheduled data sync and daily sports rating refit.

Budgets (free plans): Twelve Data 8 req/min & 800/day, The Odds API 500 credits/month
(its /events listing is free), football-data.co.uk is free CSV. Market syncs therefore
cover only the core universe (app/services/universe.py); any other instrument's data is
fetched when it is analysed.
"""

import os
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx
from arq import cron
from arq.connections import RedisSettings

from app.alerts import service as alerts
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.core.redis import get_redis
from app.db.repositories import market as mrepo
from app.db.session import SessionLocal
from app.engines.sports.training import fit_and_register
from app.paper_trading import service as paper
from app.services import data_sync as ds
from app.services import grading, universe

log = get_logger(__name__)

FX_TIMEFRAMES = ("1h", "4h", "1d")
# Daily budget (Twelve Data free plan: 800/day): one FX fetch per 5-minute run = 288/day,
# plus ~60 for the core stocks after the US close, leaving ~450/day for on-demand analyses
# (which always fetch fresh bars themselves). The slice rotates through every core pair and
# timeframe, so each is refreshed roughly every five hours.
FX_PER_RUN = 1


async def sync_market_data(ctx: dict[str, Any]) -> dict[str, int]:
    done = 0
    now = datetime.now(UTC)
    async with SessionLocal() as s:
        fx = await universe.core_instruments(s, "FOREX")
        combos = [(i, tf) for i in fx for tf in FX_TIMEFRAMES]
        if combos:
            slot = int(now.timestamp() // 300)  # one slot per 5-minute run
            for k in range(FX_PER_RUN):
                inst, tf = combos[(slot * FX_PER_RUN + k) % len(combos)]
                b = await ds.fetch_bars(s, inst, tf, limit=300)
                done += b.source == "twelvedata"
        if now.weekday() < 5 and now.hour == 21 and now.minute < 30:  # after the US close
            for inst in await universe.core_instruments(s, "STOCK"):
                b = await ds.fetch_bars(s, inst, "1d", limit=300)
                done += b.source == "twelvedata"
    log.info("sync_market_data", fetched=done)
    return {"fetched": done}


async def sync_football(ctx: dict[str, Any]) -> dict[str, int]:
    """Results, fixtures and odds from football-data.co.uk, plus free Odds API fixture
    listings for matches beyond football-data's few-day window."""
    totals = {"results": 0, "fixtures": 0, "odds_rows": 0, "listed": 0}
    async with SessionLocal() as s:
        for lg in await mrepo.list_instruments(s, "SPORTS_LEAGUE"):
            fd = await ds.sync_footballdata(s, lg)
            ev = await ds.sync_league_odds(s, lg)
            for k in ("results", "fixtures", "odds_rows"):
                totals[k] += fd.get(k, 0)
            totals["listed"] += ev.get("fixtures", 0)
    log.info("sync_football", **totals)
    return totals


async def sync_football_odds(ctx: dict[str, Any]) -> dict[str, int]:
    """Spend Odds API credits where they matter most. Cups (UCL, UEL, ...) come first: they
    have no ratings, so without odds they cannot be forecast at all. Domestic leagues get
    free odds from football-data.co.uk a few days ahead, so they come after, by priority.
    The provider's monthly budget limiter stops the run once today's allowance is used."""
    rows = 0
    async with SessionLocal() as s:

        def rank(lg: Any) -> tuple[int, int]:
            meta = lg.metadata_json or {}
            return (0 if meta.get("family") == "oddsapi" else 1, int(meta.get("odds_priority", 3)))

        for lg in sorted(await mrepo.list_instruments(s, "SPORTS_LEAGUE"), key=rank):
            if rank(lg)[1] > 2:
                continue
            rows += (await ds.sync_league_odds(s, lg, with_odds=True)).get("odds_rows", 0)
    log.info("sync_football_odds", odds_rows=rows)
    return {"odds_rows": rows}


async def refit_football_ratings(ctx: dict[str, Any]) -> dict[str, Any]:
    async with SessionLocal() as s:
        version = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
        validation = await fit_and_register(
            s, weeks=4, activate=True, version=version, log=lambda m: log.info("refit", msg=m)
        )
    return {"version": version, "validated": bool(validation)}


async def grade_predictions(ctx: dict[str, Any]) -> dict[str, int]:
    """Grade expired predictions against what happened (Phase 3)."""
    async with SessionLocal() as s:
        out = await grading.grade_due(s)
    log.info("grade_predictions", **out)
    return out


async def evaluate_alerts(ctx: dict[str, Any]) -> dict[str, int]:
    """Check every watchlist rule and deliver what fires (Phase 4)."""
    async with SessionLocal() as s:
        out = await alerts.evaluate_alerts(s, get_redis())
    if out["fired"]:
        log.info("evaluate_alerts", **out)
    return out


async def refresh_watched(ctx: dict[str, Any]) -> dict[str, int]:
    """Keep watched instruments outside the core lists fresh, within the API budget."""
    async with SessionLocal() as s:
        out = await alerts.refresh_watched(s, get_redis())
    log.info("refresh_watched", **out)
    return out


async def poll_telegram(ctx: dict[str, Any]) -> dict[str, int]:
    async with SessionLocal() as s:
        out = await alerts.poll_telegram(s, get_redis())
    if out["linked"]:
        log.info("telegram_linked", **out)
    return out


async def mark_paper(ctx: dict[str, Any]) -> dict[str, int]:
    """Fill limit orders, trigger stop-losses / take-profits and settle bets (Phase 5)."""
    async with SessionLocal() as s:
        out = await paper.mark_paper(s)
    if any(v for k, v in out.items() if k != "fetched"):
        log.info("mark_paper", **out)
    return out


async def keep_awake(ctx: dict[str, Any]) -> None:
    """On Fly.io, call our own public URL once a minute. The machine is stopped after a few
    minutes without traffic through Fly's proxy (seen even with auto-stop off on the free
    plan), which would halt this worker's schedule. Health checks don't count as traffic."""
    app = os.environ.get("FLY_APP_NAME")
    if not app:
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as c:
            await c.get(f"https://{app}.fly.dev/health")
    except httpx.HTTPError as exc:
        log.warning("keep_awake_failed", error=type(exc).__name__)


async def startup(ctx: dict[str, Any]) -> None:
    configure_logging()
    ctx["settings"] = get_settings()


async def shutdown(ctx: dict[str, Any]) -> None:
    return None


class WorkerSettings:
    redis_settings = RedisSettings.from_dsn(get_settings().redis_url)
    functions: ClassVar[list[Any]] = [
        sync_market_data,
        sync_football,
        sync_football_odds,
        refit_football_ratings,
        grade_predictions,
        evaluate_alerts,
        refresh_watched,
        poll_telegram,
        mark_paper,
        keep_awake,
    ]
    cron_jobs: ClassVar[list[Any]] = [
        cron(sync_market_data, minute=set(range(0, 60, 5)), run_at_startup=False),
        cron(sync_football, hour=set(range(0, 24, 3)), minute={10}, run_at_startup=True),
        cron(sync_football_odds, hour={7}, minute={30}, run_at_startup=False),
        cron(refit_football_ratings, hour={5}, minute={0}, run_at_startup=False),
        cron(grade_predictions, minute={7, 22, 37, 52}, run_at_startup=True),
        # Two minutes after each market sync, so a fresh bar is already stored.
        cron(evaluate_alerts, minute=set(range(2, 60, 5)), run_at_startup=False),
        cron(refresh_watched, minute={14, 44}, run_at_startup=False),
        cron(poll_telegram, minute=set(range(60)), run_at_startup=False),
        cron(mark_paper, minute={4, 19, 34, 49}, run_at_startup=False),
        cron(keep_awake, minute=set(range(60)), run_at_startup=True),
    ]
    on_startup = startup
    on_shutdown = shutdown
    job_timeout = 1800  # the refit and a first full football sync can take minutes
    # Few jobs at once and a relaxed poll: keeps memory low when sharing the API's machine
    # and Redis traffic well inside small hosted plans (cron timing is unaffected).
    max_jobs = 2
    poll_delay = 2.0
