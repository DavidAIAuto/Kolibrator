"""Fetch-and-persist routines shared by API handlers, ARQ jobs and training scripts.

Fallback ladder (spec §1.2): live provider → bars already in Postgres (freshness derived
from their real age) → explicit UNAVAILABLE. Nothing is ever synthesised.
"""

import asyncio
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models import Instrument, SportsFixture
from app.db.repositories import market as mrepo
from app.db.repositories import sports as srepo
from app.providers.base import ProviderError, ProviderUnavailable, classify_bar_freshness
from app.providers.footballdata import LEAGUES_BY_CODE as FD_LEAGUES
from app.providers.footballdata import FDMatch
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


RATE_LIMIT_POLL_S = 2.0


async def fetch_bars(
    session: AsyncSession,
    inst: Instrument,
    timeframe: str,
    limit: int = 1500,
    *,
    wait_s: float = 0.0,
) -> Bars:
    """Fresh bars from Twelve Data, else what Postgres already holds (with its real age).

    `wait_s` > 0 lets an interactive analysis wait briefly for our own per-minute limiter
    instead of silently dropping a timeframe; background jobs pass 0 and move on.
    """
    symbol = await mrepo.external_id(session, inst.id, "twelvedata") or inst.symbol
    waited = 0.0
    while True:
        try:
            bundle = await P.twelvedata().get_ohlcv(symbol, timeframe, limit)
            await mrepo.upsert_ohlcv(session, inst.id, bundle)
            await session.commit()
            df = await mrepo.load_ohlcv(session, inst.id, timeframe, limit=max(limit, 2000))
            return Bars(df, bundle.freshness, bundle.fetched_at, "twelvedata")
        except ProviderUnavailable as exc:
            if "rate limit" in str(exc) and waited < wait_s:
                await asyncio.sleep(RATE_LIMIT_POLL_S)
                waited += RATE_LIMIT_POLL_S
                continue
            log.info("bars_provider_failed_using_db", symbol=symbol, tf=timeframe, reason=str(exc))
        except ProviderError as exc:
            log.info("bars_provider_failed_using_db", symbol=symbol, tf=timeframe, reason=str(exc))
        break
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


ODDS_WINDOW_DAYS = 10


async def _team_candidates(session: AsyncSession, league: Instrument) -> dict[str, Any]:
    """Teams an Odds API name may map to: the league country's football-data teams, or every
    football-data team for cross-border competitions (UCL, UEL, ...)."""
    lg = FD_LEAGUES.get(league.symbol)
    if lg is not None:
        return await srepo.fd_teams(session, lg.country)
    return await srepo.fd_teams(session)


async def _fixtures_from_odds(
    session: AsyncSession, league: Instrument, events: list[OddsEvent], now: datetime
) -> dict[str, int]:
    """Store upcoming matches announced by The Odds API (free /events endpoint).

    Names are mapped strictly onto football-data teams (`match_team`). In leagues that
    football-data covers, an unmapped name is skipped rather than given a placeholder: its
    fixtures file lists every match a few days ahead, and a placeholder would create a
    duplicate of that match. Cross-border competitions get placeholders; the engine then
    forecasts from the bookmaker consensus.
    """
    teams = await _team_candidates(session, league)
    fd_covered = league.symbol in FD_LEAGUES
    horizon = now + timedelta(days=ODDS_WINDOW_DAYS)
    upserted = skipped = 0
    for ev in events:
        if not (now < ev.commence_time <= horizon):
            continue
        matched = [match_team(n, teams) for n in (ev.home_team, ev.away_team)]
        if None in matched and fd_covered:
            skipped += 1
            log.info(
                "odds_team_unmatched", league=league.symbol, home=ev.home_team, away=ev.away_team
            )
            continue
        ids: list[uuid.UUID] = [
            tid if tid is not None else await srepo.ensure_odds_team(session, league.symbol, n)
            for tid, n in zip(matched, (ev.home_team, ev.away_team), strict=True)
        ]
        home_id, away_id = ids
        known = await srepo.fixture_by_odds_event(session, ev.event_id)
        if known is not None:
            # The match may since have arrived from football-data (or this row was first
            # stored under a different team mapping): fold the duplicate into that row.
            canon = await srepo.find_fixture(
                session, league.id, home_id, away_id, ev.commence_time, results_only=True
            )
            if canon is not None and canon != known:
                await srepo.merge_fixture_into(session, known, canon)
                continue
        if known is None:
            same = await srepo.find_fixture(session, league.id, home_id, away_id, ev.commence_time)
            if same is not None:
                # Already stored from football-data: remember the event id for odds lookups.
                fx = await session.get(SportsFixture, same)
                if fx is not None and "odds_event_id" not in fx.metadata_json:
                    fx.metadata_json = {**fx.metadata_json, "odds_event_id": ev.event_id}
                continue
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
    await session.commit()
    return {"fixtures": upserted, "unmatched": skipped}


async def sync_league_odds(
    session: AsyncSession, league: Instrument, *, with_odds: bool = False
) -> dict[str, int]:
    """Fixtures from The Odds API (free) and, if `with_odds`, their prices (2 credits/call)."""
    sport_key = await mrepo.external_id(session, league.id, "oddsapi")
    if not sport_key:
        return {}
    now = datetime.now(UTC)
    try:
        listed = await P.oddsapi().list_events(sport_key)
    except ProviderError as exc:
        log.info("odds_events_failed", league=league.symbol, reason=str(exc))
        listed = []
    out = await _fixtures_from_odds(session, league, listed, now)
    if not with_odds:
        return out
    try:
        events = await P.oddsapi().get_events(sport_key)
    except ProviderError as exc:
        log.info("odds_sync_failed", league=league.symbol, reason=str(exc))
        return out
    by_id = {ev.event_id: ev for ev in events}
    upcoming = await srepo.upcoming_fixtures(
        session, now, now + timedelta(days=ODDS_WINDOW_DAYS), [league.id]
    )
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
    out["odds_rows"] = await srepo.insert_odds(session, rows)
    await session.commit()
    log.info("odds_sync", league=league.symbol, **out)
    return out


# ------------------------------------------------------------------ football-data.co.uk
FD_HISTORY_DAYS = 3 * 365  # rating fits use 2 years; keep a season more for form/xG


def _fd_fixture_row(league: Instrument, m: FDMatch, home_id: Any, away_id: Any) -> dict[str, Any]:
    return {
        "league_id": league.id,
        "season": str(current_season(m.kickoff_at.date())),
        "home_team_id": home_id,
        "away_team_id": away_id,
        "kickoff_at": m.kickoff_at,
        "status": "FT" if m.finished else "SCHEDULED",
        "home_score_ft": m.home_goals,
        "away_score_ft": m.away_goals,
        "home_score_ht": m.home_ht,
        "away_score_ht": m.away_ht,
        "metadata_json": {"fd_key": m.natural_key, "source": "footballdata"},
    }


async def sync_footballdata(
    session: AsyncSession, league: Instrument, *, results: bool = True
) -> dict[str, int]:
    """Results (+ xG/shots stats) and upcoming fixtures (+ pre-match odds) for one league.

    Idempotent: finished matches already stored are skipped; scheduled ones are updated
    (kick-off moves, results arriving) and their odds snapshots appended.
    """
    lg = FD_LEAGUES.get(league.symbol)
    if lg is None:
        return {"results": 0, "fixtures": 0, "odds_rows": 0}
    fd = P.footballdata()
    now = datetime.now(UTC)
    known = await srepo.fixture_keys(session, league.id)
    teams: dict[str, Any] = {}

    async def team(name: str) -> Any:
        if name not in teams:
            teams[name] = await srepo.ensure_fd_team(session, lg.country, name)
        return teams[name]

    n_res = n_fx = n_odds = 0
    if results:
        try:
            finished = await fd.results(lg)
        except ProviderError as exc:
            log.info("fd_results_failed", league=lg.code, reason=str(exc))
            finished = []
        since = now - timedelta(days=FD_HISTORY_DAYS)
        stats_rows: list[dict[str, Any]] = []
        for m in finished:
            if m.kickoff_at < since:
                continue
            fid = known.get(m.natural_key)
            if fid is not None:
                fx = await session.get(SportsFixture, fid)
                if fx is not None and fx.status == "FT":
                    continue  # already final
            hid, aid = await team(m.home), await team(m.away)
            fid = await srepo.upsert_fixture(session, _fd_fixture_row(league, m, hid, aid))
            known[m.natural_key] = fid
            n_res += 1
            for side, tid, is_home in (("home", hid, True), ("away", aid, False)):
                st = m.stats.get(side) or {}
                if any(v is not None for v in st.values()):
                    stats_rows.append({"fixture_id": fid, "team_id": tid, "is_home": is_home, **st})
        await srepo.upsert_fixture_stats(session, stats_rows)
        await session.commit()

    try:
        upcoming, modified = await fd.upcoming(lg)
    except ProviderError as exc:
        log.info("fd_fixtures_failed", league=lg.code, reason=str(exc))
        upcoming, modified = [], None
    odds_rows: list[dict[str, Any]] = []
    for m in upcoming:
        if m.kickoff_at <= now:
            continue
        hid, aid = await team(m.home), await team(m.away)
        fid = await srepo.upsert_fixture(session, _fd_fixture_row(league, m, hid, aid))
        known[m.natural_key] = fid
        n_fx += 1
        captured = modified or now
        odds_rows += [
            {
                "captured_at": captured,
                "fixture_id": fid,
                "bookmaker": o.bookmaker,
                "market_type": o.market_type,
                "selection": o.selection,
                "line_value": o.line_value,
                "decimal_odds": o.decimal_odds,
                "is_closing": False,
            }
            for o in m.odds
        ]
    n_odds = await srepo.insert_odds(session, odds_rows)
    await session.commit()
    log.info("fd_sync", league=lg.code, results=n_res, fixtures=n_fx, odds_rows=n_odds)
    return {"results": n_res, "fixtures": n_fx, "odds_rows": n_odds}
