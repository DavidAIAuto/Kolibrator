"""Live goals board: today's and live scores (football-data.org) next to the model's own
pre-match forecast, with "on track" during play and "right / wrong" at full time.

- Matches are linked to our fixtures by league, kick-off (±3 h) and strict team-name
  matching (`oddsapi.match_team`). No confident match → no forecast, never a guess.
- Only system forecasts (no owner) are shown: users' own forecasts stay private. If a
  covered match has none yet and has not kicked off, one is made (a few per build).
- Final scores are written back to the fixture, so forecasts are graded right after the
  final whistle instead of when football-data.co.uk publishes results the next day.
- The whole board is cached for 30 s: any number of visitors costs one build.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import get_logger
from app.core.redis import get_redis
from app.db.models import SportsFixture
from app.db.repositories import predictions as prepo
from app.db.repositories import sports as srepo
from app.providers.base import ProviderError
from app.providers.footballdataorg import COMPETITION_TO_LEAGUE, LiveMatch
from app.providers.oddsapi import match_team
from app.schemas.live import LiveBoardOut, LiveForecast, LiveMatchOut
from app.services import providers as P

log = get_logger(__name__)

BOARD_KEY = "aq:live:board"
BOARD_TTL_SECONDS = 30
KICKOFF_TOLERANCE = timedelta(hours=3)
WINDOW = timedelta(hours=24)
NEW_FORECASTS_PER_BUILD = 4

NOTE_NOT_COVERED = "We don't forecast this competition."
NOTE_NO_MATCH = "We couldn't link this match to our fixtures, so there is no forecast."
NOTE_TOO_LATE = "No forecast was made before kick-off."
NOTE_HELD_BACK = "The model held back on this match (not enough reliable data)."


@dataclass(frozen=True)
class FixtureRef:
    id: uuid.UUID
    league: str
    home: str
    away: str
    kickoff_at: datetime
    status: str


HALF = 45
# Without an observed restart: 15 min break plus about 2 min of first-half stoppage time.
ASSUMED_BREAK_MIN = 17
SECOND_HALF_KEY = "aq:live:2h:{id}"
SEEN_HT_KEY = "aq:live:ht:{id}"


def estimate_clock(
    status: str, kickoff: datetime, now: datetime, second_half_start: datetime | None
) -> str | None:
    """Approximate match clock for a match in play; None otherwise."""
    if status == "HT":
        return "HT"
    if status != "LIVE":
        return None
    elapsed = int((now - kickoff).total_seconds() // 60)
    if second_half_start is None and elapsed <= HALF + ASSUMED_BREAK_MIN:
        # Still in play before the usual restart time: first half (or its stoppage time).
        return f"~{max(elapsed, 1)}'" if elapsed <= HALF else "45+'"
    if second_half_start is not None:
        minute = HALF + 1 + int((now - second_half_start).total_seconds() // 60)
    else:
        minute = max(elapsed - ASSUMED_BREAK_MIN, HALF + 1)
    return "90+'" if minute > 90 else f"~{minute}'"


async def _second_half_start(redis: Redis, m: LiveMatch, now: datetime) -> datetime | None:
    """Remember when a match is first seen back in play after half-time."""
    try:
        if m.status == "HT":
            await redis.set(SEEN_HT_KEY.format(id=m.ext_id), "1", ex=4 * 3600)
            return None
        if m.status != "LIVE":
            return None
        key = SECOND_HALF_KEY.format(id=m.ext_id)
        if await redis.exists(SEEN_HT_KEY.format(id=m.ext_id)):
            await redis.set(key, now.isoformat(), ex=4 * 3600, nx=True)
        raw = await redis.get(key)
        return datetime.fromisoformat(raw) if raw else None
    except Exception:  # Redis down: fall back to the assumed break length
        return None


def outcome_of(home: int, away: int) -> str:
    return "HOME" if home > away else "AWAY" if home < away else "DRAW"


def verdict_for(status: str, pick: str | None, home: int | None, away: int | None) -> str | None:
    """RIGHT/WRONG at full time, ON_TRACK/OFF_TRACK while the ball is rolling."""
    if pick not in ("HOME", "DRAW", "AWAY") or home is None or away is None:
        return None
    hit = outcome_of(home, away) == pick
    if status == "FT":
        return "RIGHT" if hit else "WRONG"
    if status in ("LIVE", "HT"):
        return "ON_TRACK" if hit else "OFF_TRACK"
    return None


def match_fixture(m: LiveMatch, candidates: list[FixtureRef]) -> FixtureRef | None:
    """Our fixture for a live match, or None. Both team names must point to the same
    fixture in the same league within ±3 h of kick-off."""
    league = COMPETITION_TO_LEAGUE.get(m.competition_code)
    if league is None:
        return None
    near = [
        f
        for f in candidates
        if f.league == league and abs(f.kickoff_at - m.kickoff_at) <= KICKOFF_TOLERANCE
    ]
    if not near:
        return None
    homes = {f.home: f for f in near}
    aways = {f.away: f for f in near}
    home = next(
        (r for n in (m.home_names or (m.home,)) if (r := match_team(n, homes)) is not None), None
    )
    away = next(
        (r for n in (m.away_names or (m.away,)) if (r := match_team(n, aways)) is not None), None
    )
    return home if home is not None and home is away else None


async def _write_back_result(session: AsyncSession, ref: FixtureRef, m: LiveMatch) -> bool:
    """Record a final score from the live feed so grading can run straight away."""
    if m.status != "FT" or ref.status == "FT" or m.home_score is None or m.away_score is None:
        return False
    fx = await session.get(SportsFixture, ref.id)
    if fx is None or fx.status == "FT":
        return False
    fx.status = "FT"
    fx.home_score_ft, fx.away_score_ft = m.home_score, m.away_score
    if m.ht_home is not None and m.ht_away is not None:
        fx.home_score_ht, fx.away_score_ht = m.ht_home, m.ht_away
    return True


async def _make_forecast(session: AsyncSession, fixture_id: uuid.UUID) -> None:
    from app.services.analysis import analyze_fixture  # heavy import, only when needed

    try:
        await analyze_fixture(session, fixture_id, None)  # system-owned
    except Exception as exc:  # a failed forecast must not break the board
        log.warning("live_forecast_failed", fixture=str(fixture_id), error=str(exc))
        await session.rollback()


async def build_board(session: AsyncSession, now: datetime | None = None) -> LiveBoardOut:
    now = now or datetime.now(UTC)
    if get_settings().football_data_org_api_key is None:
        return LiveBoardOut(available=False, stale=False, updated_at=now, matches=[])
    try:
        matches, stale = await P.footballdataorg().matches(
            (now - WINDOW).date(), (now + WINDOW).date()
        )
    except ProviderError as exc:
        log.warning("live_feed_unavailable", error=str(exc))
        return LiveBoardOut(available=True, stale=True, updated_at=now, matches=[])
    matches = [
        m for m in matches if m.status in ("LIVE", "HT") or abs(m.kickoff_at - now) <= WINDOW
    ]

    rows = await srepo.fixtures_for_live(
        session,
        list(COMPETITION_TO_LEAGUE.values()),
        now - WINDOW - KICKOFF_TOLERANCE,
        now + WINDOW + KICKOFF_TOLERANCE,
    )
    refs = [FixtureRef(f.id, lg, h, a, f.kickoff_at, f.status) for f, lg, h, a in rows]
    linked = {m.ext_id: match_fixture(m, refs) for m in matches}

    wrote = False
    for m in matches:
        ref = linked[m.ext_id]
        if ref is not None:
            wrote = await _write_back_result(session, ref, m) or wrote
    if wrote:
        await session.commit()

    forecasts = await prepo.latest_system_forecasts(
        session, [r.id for r in linked.values() if r is not None]
    )
    made = 0
    for m in sorted(matches, key=lambda x: x.kickoff_at):
        ref = linked[m.ext_id]
        if (
            ref is not None
            and ref.id not in forecasts
            and m.status == "UPCOMING"
            and ref.kickoff_at > now
            and made < NEW_FORECASTS_PER_BUILD
        ):
            await _make_forecast(session, ref.id)
            made += 1
    if made:
        forecasts = await prepo.latest_system_forecasts(
            session, [r.id for r in linked.values() if r is not None]
        )

    redis = get_redis()
    out: list[LiveMatchOut] = []
    for m in matches:
        ref = linked[m.ext_id]
        fc: LiveForecast | None = None
        note: str | None = None
        p = forecasts.get(ref.id) if ref else None
        if m.competition_code not in COMPETITION_TO_LEAGUE:
            note = NOTE_NOT_COVERED
        elif ref is None:
            note = NOTE_NO_MATCH
        elif p is None or p.created_at > m.kickoff_at:
            note = NOTE_TOO_LATE
        elif p.abstained:
            note = NOTE_HELD_BACK
        else:
            fc = LiveForecast(
                outcome=p.predicted_outcome,
                probabilities=p.probabilities_json,
                confidence_label=p.model_confidence_label,
                issued_at=p.created_at,
            )
        out.append(
            LiveMatchOut(
                id=m.ext_id,
                competition_code=m.competition_code,
                competition=m.competition_name,
                home=m.home,
                away=m.away,
                kickoff_at=m.kickoff_at,
                status=m.status,
                clock=estimate_clock(
                    m.status, m.kickoff_at, now, await _second_half_start(redis, m, now)
                ),
                home_score=m.home_score,
                away_score=m.away_score,
                ht_home=m.ht_home,
                ht_away=m.ht_away,
                forecast=fc,
                forecast_note=note,
                verdict=verdict_for(
                    m.status, fc.outcome if fc else None, m.home_score, m.away_score
                ),
            )
        )
    return LiveBoardOut(available=True, stale=stale, updated_at=now, matches=order_board(out))


def order_board(rows: list[LiveMatchOut]) -> list[LiveMatchOut]:
    """Live first, then upcoming (soonest first), finished (latest first), then the rest."""
    live = sorted((r for r in rows if r.status in ("LIVE", "HT")), key=lambda r: r.kickoff_at)
    upcoming = sorted((r for r in rows if r.status == "UPCOMING"), key=lambda r: r.kickoff_at)
    done = sorted((r for r in rows if r.status == "FT"), key=lambda r: r.kickoff_at, reverse=True)
    rest = [r for r in rows if r.status not in ("LIVE", "HT", "UPCOMING", "FT")]
    return live + upcoming + done + rest


async def cached_board(session: AsyncSession, redis: Redis) -> LiveBoardOut:
    """The board from a 30 s cache, rebuilt when it expires."""
    raw: Any = None
    try:
        raw = await redis.get(BOARD_KEY)
    except Exception:  # Redis down: build directly
        raw = None
    if raw:
        return LiveBoardOut.model_validate(json.loads(raw))
    board = await build_board(session)
    try:
        await redis.set(BOARD_KEY, board.model_dump_json(), ex=BOARD_TTL_SECONDS)
    except Exception:
        log.warning("live_board_cache_unavailable")
    return board
