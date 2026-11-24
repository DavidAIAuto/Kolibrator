"""Fetch-and-persist routines shared by API handlers, ARQ jobs and training scripts.

Fallback ladder (spec §1.2): live provider → bars already in Postgres (freshness derived
from their real age) → explicit UNAVAILABLE. Nothing is ever synthesised.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models import Instrument
from app.db.repositories import market as mrepo
from app.db.repositories import sports as srepo
from app.providers.base import ProviderError, classify_bar_freshness
from app.providers.oddsapi import OddsEvent, match_event, match_team
from app.schemas.prediction import FreshnessStatus
from app.services import providers as P

log = get_logger(__name__)


@dataclass
class Bars:
    frame: pd.DataFrame
    freshness: FreshnessStatus
    as_of: datetime | None  # provider fetch time or last DB fetch time
    source: str


async def fetch_bars(
    session: AsyncSession, inst: Instrument, timeframe: str, limit: int = 1500
) -> Bars:
    symbol = await mrepo.external_id(session, inst.id, "twelvedata") or inst.symbol
    try:
        bundle = await P.twelvedata().get_ohlcv(symbol, timeframe, limit)
        await mrepo.upsert_ohlcv(session, inst.id, bundle)
        await session.commit()
        df = await mrepo.load_ohlcv(session, inst.id, timeframe, limit=max(limit, 2000))
        return Bars(df, bundle.freshness, bundle.fetched_at, "twelvedata")
    except ProviderError as exc:
        log.info("bars_provider_failed_using_db", symbol=symbol, tf=timeframe, reason=str(exc))
    df = await mrepo.load_ohlcv(session, inst.id, timeframe, limit=max(limit, 2000))
    if df.empty:
        return Bars(df, FreshnessStatus.UNAVAILABLE, None, "none")
    last_bar = pd.Timestamp(df.index[-1]).to_pydatetime()
    fresh = classify_bar_freshness(last_bar, timeframe, is_delayed=inst.domain == "STOCK")
    fetched = pd.Timestamp(df["fetched_at"].max()).to_pydatetime()
    if datetime.now(UTC) - fetched > timedelta(hours=6):
        fresh = FreshnessStatus.STALE  # nothing has refreshed these bars recently
    return Bars(df, fresh, fetched, "database")


async def sync_fundamentals(session: AsyncSession, inst: Instrument) -> bool:
    symbol = await mrepo.external_id(session, inst.id, "fmp") or inst.symbol
    try:
        snaps = await P.fmp().get_financials(symbol)
    except ProviderError as exc:
        log.info("fundamentals_unavailable", symbol=symbol, reason=str(exc))
        return False
    await mrepo.upsert_fundamentals(session, inst.id, snaps)
    await session.commit()
    return True


async def earnings_info(symbol: str) -> tuple[date | None, list[date], bool]:
    """(next earnings date, past earnings dates, feed_ok)."""
    try:
        events = await P.fmp().get_earnings_calendar(symbol)
    except ProviderError:
        return None, [], False
    today = datetime.now(UTC).date()
    upcoming = [e.date for e in events if e.date >= today]
    past = [e.date for e in events if e.date < today]
    return (min(upcoming) if upcoming else None), past, True


# ------------------------------------------------------------------ sports
def current_season(d: date) -> int:
    return d.year if d.month >= 7 else d.year - 1


async def sync_league(
    session: AsyncSession, league: Instrument, seasons: list[int], with_stats: bool = False
) -> dict[str, int]:
    """Upsert fixtures/results (and optionally per-fixture stats incl. xG) for seasons."""
    af_id = await mrepo.external_id(session, league.id, "apifootball")
    if not af_id:
        return {"fixtures": 0, "stats": 0}
    n_fx = n_st = 0
    for season in seasons:
        try:
            fixtures = await P.apifootball().get_season_results(af_id, season)
        except ProviderError as exc:
            log.info("league_sync_failed", league=league.symbol, season=season, reason=str(exc))
            continue
        for f in fixtures:
            hid = await srepo.ensure_team(session, league.symbol, str(f.home_id), f.home_name)
            aid = await srepo.ensure_team(session, league.symbol, str(f.away_id), f.away_name)
            fid = await srepo.upsert_fixture(
                session,
                {
                    "league_id": league.id,
                    "season": str(f.season),
                    "home_team_id": hid,
                    "away_team_id": aid,
                    "kickoff_at": f.kickoff_at,
                    "status": f.status,
                    "home_score_ft": f.home_ft,
                    "away_score_ft": f.away_ft,
                    "home_score_ht": f.home_ht,
                    "away_score_ht": f.away_ht,
                    "venue": f.venue,
                    "metadata_json": {
                        "af_fixture_id": f.af_fixture_id,
                        "af_home_id": f.home_id,
                        "af_away_id": f.away_id,
                    },
                },
            )
            n_fx += 1
            if with_stats and f.status == "FT":
                try:
                    stats = await P.apifootball().get_fixture_stats(str(f.af_fixture_id))
                except ProviderError:
                    continue
                id_map = {f.home_id: (hid, True), f.away_id: (aid, False)}
                rows = []
                for s in stats:
                    tid, is_home = id_map.get(s["team_id"], (None, False))
                    if tid is None:
                        continue
                    opp = next((x for x in stats if x["team_id"] != s["team_id"]), None)
                    rows.append(
                        {
                            "fixture_id": fid,
                            "team_id": tid,
                            "is_home": is_home,
                            "xg": s["xg"],
                            "xga": opp["xg"] if opp else None,
                            "shots": s["shots"],
                            "shots_on_target": s["shots_on_target"],
                            "possession_pct": s["possession_pct"],
                            "corners": s["corners"],
                            "yellow_cards": s["yellow_cards"],
                            "red_cards": s["red_cards"],
                        }
                    )
                await srepo.upsert_fixture_stats(session, rows)
                n_st += len(rows)
        await session.commit()
    return {"fixtures": n_fx, "stats": n_st}


async def _fixtures_from_odds(
    session: AsyncSession, league: Instrument, events: list[OddsEvent], now: datetime
) -> int:
    """Store upcoming matches that only The Odds API knows about.

    Fallback for API-Football plans without current-season access. Team names are mapped
    onto existing (rated) teams with `match_team`; unknown teams get an unrated placeholder,
    on which the engine abstains. Matches already stored from API-Football are left alone.
    """
    teams = await srepo.league_teams(session, league.id)
    upserted = 0
    for ev in events:
        if ev.commence_time <= now:
            continue
        ids = []
        for name in (ev.home_team, ev.away_team):
            tid = match_team(name, teams)
            if tid is None:
                tid = await srepo.ensure_odds_team(session, league.symbol, name)
                log.info("odds_team_unmatched", league=league.symbol, team=name)
            ids.append(tid)
        home_id, away_id = ids
        known = await srepo.fixture_by_odds_event(session, ev.event_id)
        if known is None and await srepo.find_fixture(
            session, league.id, home_id, away_id, ev.commence_time
        ):
            continue  # same match already stored from API-Football
        await srepo.upsert_fixture(
            session,
            {
                "league_id": league.id,
                "season": str(current_season(ev.commence_time.date())),
                "home_team_id": home_id,
                "away_team_id": away_id,
                "kickoff_at": ev.commence_time,
                "status": "SCHEDULED",
                "metadata_json": {"odds_event_id": ev.event_id, "source": "oddsapi"},
            },
        )
        upserted += 1
    return upserted


async def sync_league_odds(session: AsyncSession, league: Instrument) -> int:
    sport_key = await mrepo.external_id(session, league.id, "oddsapi")
    if not sport_key:
        return 0
    try:
        events = await P.oddsapi().get_events(sport_key)
    except ProviderError as exc:
        log.info("odds_sync_failed", league=league.symbol, reason=str(exc))
        return 0
    now = datetime.now(UTC)
    n_fx = await _fixtures_from_odds(session, league, events, now)
    by_id = {ev.event_id: ev for ev in events}
    upcoming = await srepo.upcoming_fixtures(session, now, now + timedelta(days=10), [league.id])
    rows: list[dict[str, Any]] = []
    for item in upcoming:
        fx = item["fixture"]
        ev = by_id.get(str(fx.metadata_json.get("odds_event_id", ""))) or match_event(
            events, item["home"], item["away"], fx.kickoff_at
        )
        if ev is None:
            continue
        closing = fx.kickoff_at - now <= timedelta(minutes=5)
        # captured_at is the bookmaker's own update time, not ours: a cached replay of old
        # odds then dedupes on the primary key instead of being re-stamped as fresh.
        rows += [
            {
                "captured_at": ln.last_update,
                "fixture_id": fx.id,
                "bookmaker": ln.bookmaker,
                "market_type": ln.market_type,
                "selection": ln.selection,
                "line_value": ln.line_value,
                "decimal_odds": ln.decimal_odds,
                "is_closing": closing,
            }
            for ln in ev.lines
        ]
    n = await srepo.insert_odds(session, rows)
    await session.commit()
    log.info("odds_sync", league=league.symbol, fixtures_upserted=n_fx, odds_rows=n)
    return n
