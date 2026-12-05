"""Domain analysis orchestration: data → engine (thread) → persisted prediction."""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.db.models import Instrument, Prediction, SportsFixture
from app.db.repositories import market as mrepo
from app.db.repositories import predictions as prepo
from app.db.repositories import sports as srepo
from app.engines.common.registry import get_active_model
from app.engines.common.result import EngineResult
from app.engines.forex import engine as fx_engine
from app.engines.forex.features import MTF_CONTEXT
from app.engines.sports import engine as sp_engine
from app.engines.sports.features import Absence
from app.engines.stocks import engine as st_engine
from app.engines.stocks import fundamentals as fd
from app.providers.base import ProviderError
from app.schemas.prediction import FreshnessStatus
from app.services import data_sync as ds
from app.services import providers as P

FX_HORIZONS = ("15m", "1h", "4h", "1d", "1w")
# An interactive analysis may wait this long per timeframe for the per-minute data limit
# rather than run with missing context (4 FX timeframes fit in one 60-second window).
INTERACTIVE_WAIT_S = 30.0
STOCK_HORIZONS = ("1d", "1w", "1m")


class InvalidRequest(AppError):
    code = "invalid_request"


@dataclass
class AnalysisOutcome:
    result: EngineResult
    prediction: Prediction | None  # None when no model is deployed (nothing to attribute)
    chart: dict[str, Any] | None


def chart_bars(df: pd.DataFrame, n: int = 300) -> list[dict[str, Any]]:
    tail = df.tail(n)
    times = pd.DatetimeIndex(tail.index)
    return [
        {
            "time": int(t.timestamp()),
            "open": r.open,
            "high": r.high,
            "low": r.low,
            "close": r.close,
        }
        for t, (_, r) in zip(times, tail.iterrows(), strict=True)
    ]


async def _persist(
    session: AsyncSession,
    r: EngineResult,
    model_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    **fk: uuid.UUID | None,
) -> Prediction | None:
    if model_id is None:
        return None
    row = await prepo.save_prediction(session, r, model_id=model_id, user_id=user_id, **fk)
    await session.commit()
    return row


# ------------------------------------------------------------------ forex
async def analyze_forex(
    session: AsyncSession, symbol: str, horizon: str, user_id: uuid.UUID | None
) -> AnalysisOutcome:
    if horizon not in FX_HORIZONS:
        raise InvalidRequest(f"Choose one of these time frames: {', '.join(FX_HORIZONS)}")
    inst = await mrepo.get_instrument(session, "FOREX", symbol)
    if inst is None:
        raise NotFoundError(f"Unknown FX pair {symbol}")
    md = inst.metadata_json
    meta = fx_engine.FxInstrumentMeta(
        symbol,
        md.get("base_ccy", symbol[:3]),
        md.get("quote_ccy", symbol[-3:]),
        float(md.get("pip_size", 0.0001)),
        inst.asset_class_tier or "MAJOR",
    )
    frames: dict[str, pd.DataFrame] = {}
    stamps: dict[str, datetime] = {}
    primary = FreshnessStatus.UNAVAILABLE
    for tf in MTF_CONTEXT[horizon]:
        b = await ds.fetch_bars(
            session, inst, tf, limit=1500 if tf == horizon else 600, wait_s=INTERACTIVE_WAIT_S
        )
        frames[tf] = b.frame
        if b.as_of:
            stamps[f"{b.source}:{tf}"] = b.as_of
        if tf == horizon:
            primary = b.freshness
    now = datetime.now(UTC)
    rows = await mrepo.economic_events_between(
        session, [meta.base_ccy, meta.quote_ccy], now - timedelta(hours=1), now + timedelta(days=8)
    )
    events = (
        [
            fx_engine.EconEvent(e.event_name, e.currency, e.impact_level, e.scheduled_at)
            for e in rows
        ]
        if rows
        else None
    )  # empty table ⇒ calendar feed not populated
    active = await get_active_model(session, "FOREX", fx_engine.model_name_for(horizon))
    result = await asyncio.to_thread(
        fx_engine.analyze_forex,
        meta=meta,
        horizon=horizon,
        frames=frames,
        freshness=primary,
        provider_timestamps=stamps,
        events=events,
        model=active.artifact if active else None,
        as_of=now,
    )
    pred = await _persist(
        session, result, active.id if active else None, user_id, instrument_id=inst.id
    )
    base = frames.get(horizon, pd.DataFrame())
    return AnalysisOutcome(result, pred, {"bars": chart_bars(base)} if not base.empty else None)


# ------------------------------------------------------------------ stocks
async def _peer_metrics(
    session: AsyncSession, exclude: uuid.UUID, as_of: datetime
) -> list[fd.FundamentalMetrics]:
    # Only stocks with stored fundamentals can be peers; never scan the whole listing.
    peers = [
        i
        for i in await mrepo.instruments_with_fundamentals(session)
        if i.id != exclude and i.asset_class_tier == "US_EQUITY"
    ]
    out = []
    for p in peers:
        pit = await mrepo.load_fundamentals_pit(session, p.id, as_of.date())
        if not pit:
            continue
        df = await mrepo.load_ohlcv(session, p.id, "1d", limit=5, until=as_of)
        price = float(df["close"].iloc[-1]) if not df.empty else None
        out.append(fd.compute_metrics(pit, price))
    return out


async def analyze_stock(
    session: AsyncSession, symbol: str, horizon: str, user_id: uuid.UUID | None
) -> AnalysisOutcome:
    if horizon not in STOCK_HORIZONS:
        raise InvalidRequest(f"Choose one of these time frames: {', '.join(STOCK_HORIZONS)}")
    inst = await mrepo.get_instrument(session, "STOCK", symbol)
    if inst is None:
        raise NotFoundError(f"Unknown stock {symbol}")
    bars = await ds.fetch_bars(session, inst, "1d", limit=1500, wait_s=INTERACTIVE_WAIT_S)
    spy_inst = await mrepo.get_instrument(session, "STOCK", "SPY")
    spy = (
        await ds.fetch_bars(session, spy_inst, "1d", limit=1500, wait_s=INTERACTIVE_WAIT_S)
        if spy_inst
        else None
    )
    fund_ok = await ds.sync_fundamentals(session, inst)
    now = datetime.now(UTC)
    pit_all = await mrepo.load_fundamentals_pit(session, inst.id, now.date())
    next_e, past_e, earn_ok = await ds.earnings_info(symbol)
    inputs = st_engine.StockInputs(
        symbol=symbol,
        bars=bars.frame,
        spy_bars=spy.frame if spy else None,
        fundamentals=pit_all if (fund_ok or pit_all) else None,
        peer_metrics=await _peer_metrics(session, inst.id, now),
        next_earnings=next_e,
        earnings_feed_ok=earn_ok,
        past_earnings=past_e,
    )
    stamps = {f"{bars.source}:1d": bars.as_of} if bars.as_of else {}
    active = await get_active_model(session, "STOCK", st_engine.model_name_for(horizon))
    result = await asyncio.to_thread(
        st_engine.analyze_stock,
        inputs=inputs,
        horizon=horizon,
        model=active.artifact if active else None,
        freshness=bars.freshness,
        provider_timestamps=stamps,
        as_of=now,
    )
    pred = await _persist(
        session, result, active.id if active else None, user_id, instrument_id=inst.id
    )
    return AnalysisOutcome(
        result, pred, {"bars": chart_bars(bars.frame, 250)} if not bars.frame.empty else None
    )


# ------------------------------------------------------------------ sports
async def _absences(
    fx: SportsFixture, home_af: int, away_af: int
) -> tuple[list[Absence] | None, list[Absence] | None, bool]:
    if "af_fixture_id" not in fx.metadata_json:
        # Fixture known only from The Odds API: no injury/lineup source to query.
        return None, None, fx.lineup_confirmed
    try:
        info = await P.apifootball().get_injuries_lineups(str(fx.metadata_json["af_fixture_id"]))
        season = int(fx.season)
        shares = {
            home_af: await P.apifootball().team_goal_shares(home_af, season),
            away_af: await P.apifootball().team_goal_shares(away_af, season),
        }
    except ProviderError:
        return None, None, fx.lineup_confirmed
    split: dict[int, list[Absence]] = {home_af: [], away_af: []}
    for a in info["absences"]:
        if a["team_id"] in split:
            share = shares.get(a["team_id"], {}).get(a["player_id"], 0.0)
            split[a["team_id"]].append(Absence(a["player"], a["status"], share))
    return split[home_af], split[away_af], bool(info["lineup_confirmed"])


RATINGS_MAX_AGE = timedelta(days=3)  # the worker refits daily


def odds_freshness(
    captured_at: datetime | None, kickoff: datetime, now: datetime
) -> FreshnessStatus:
    """Pre-match prices move slowly days out and fast near kick-off, so how old odds may
    be before they count as stale depends on the time left to kick-off."""
    if captured_at is None:
        return FreshnessStatus.UNAVAILABLE
    to_kickoff = kickoff - now
    if to_kickoff <= timedelta(hours=6):
        tolerance = timedelta(hours=1)
    elif to_kickoff <= timedelta(hours=48):
        tolerance = timedelta(hours=8)
    else:
        tolerance = timedelta(hours=36)
    return FreshnessStatus.LIVE if now - captured_at <= tolerance else FreshnessStatus.STALE


async def analyze_fixture(
    session: AsyncSession, fixture_id: uuid.UUID, user_id: uuid.UUID | None
) -> AnalysisOutcome:
    fx = await session.get(SportsFixture, fixture_id)
    if fx is None:
        raise NotFoundError("Match not found")
    if fx.status in ("PST", "CANC"):
        raise InvalidRequest("This match was postponed or cancelled, so there is no forecast")
    if fx.kickoff_at <= datetime.now(UTC):
        raise InvalidRequest("The match has kicked off, so pre-match forecasts are closed")
    teams = {
        i.id: i
        for i in (
            await session.execute(
                select(Instrument).where(
                    Instrument.id.in_([fx.home_team_id, fx.away_team_id, fx.league_id])
                )
            )
        ).scalars()
    }
    home, away, league = teams[fx.home_team_id], teams[fx.away_team_id], teams[fx.league_id]
    now = datetime.now(UTC)
    cutoff = min(now, fx.kickoff_at)
    history = await srepo.team_history(session, [home.id, away.id], before=cutoff)
    odds_1x2, cap1 = await srepo.latest_odds(session, fx.id, "1X2", cutoff)
    odds_ou, _ = await srepo.latest_odds(session, fx.id, "OU_2_5", cutoff)
    meta = fx.metadata_json
    h_abs, a_abs, lineup_ok = await _absences(
        fx, int(meta.get("af_home_id", 0)), int(meta.get("af_away_id", 0))
    )
    ctx = sp_engine.FixtureContext(
        str(fx.id),
        league.symbol,
        home.symbol,
        away.symbol,
        home.display_name,
        away.display_name,
        fx.kickoff_at,
        lineup_ok or fx.lineup_confirmed,
    )
    inputs = sp_engine.SportsInputs(
        history, odds_1x2 or None, odds_ou or None, None, h_abs, a_abs, cap1
    )
    freshness = odds_freshness(cap1, fx.kickoff_at, now)
    active = await get_active_model(session, "SPORTS", sp_engine.MODEL_NAME)
    ratings_freshness = (
        FreshnessStatus.LIVE
        if active and active.row.deployed_at and now - active.row.deployed_at <= RATINGS_MAX_AGE
        else FreshnessStatus.STALE
    )
    result = await asyncio.to_thread(
        sp_engine.analyze_fixture,
        ctx=ctx,
        inputs=inputs,
        model=active.artifact if active else None,
        freshness=freshness,
        provider_timestamps={"bookmaker_odds": cap1} if cap1 else {},
        as_of=now,
        ratings_freshness=ratings_freshness,
    )
    pred = await _persist(session, result, active.id if active else None, user_id, fixture_id=fx.id)
    return AnalysisOutcome(result, pred, None)
