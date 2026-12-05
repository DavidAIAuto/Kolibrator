"""Fixtures, stats, odds snapshots and team identity persistence."""

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import (
    Instrument,
    PaperSportsBet,
    Prediction,
    ProviderMapping,
    SportsFixture,
    SportsFixtureStats,
    SportsOddsSnapshot,
)
from app.engines.sports.devig import OddsQuote
from app.engines.sports.dixon_coles import DCMatch
from app.engines.sports.features import TeamMatch
from app.providers.oddsapi import normalize_team


async def ensure_team(
    session: AsyncSession, league_code: str, af_team_id: str, name: str
) -> uuid.UUID:
    """Teams are canonical instruments: domain SPORTS_TEAM, symbol AF_<api-football id>."""
    symbol = f"AF_{af_team_id}"
    stmt = (
        insert(Instrument)
        .values(
            domain="SPORTS_TEAM",
            symbol=symbol,
            display_name=name,
            asset_class_tier="FOOTBALL",
            metadata_json={"league": league_code, "name": name},
        )
        .on_conflict_do_update(index_elements=["domain", "symbol"], set_={"display_name": name})
        .returning(Instrument.id)
    )
    tid = (await session.execute(stmt)).scalar_one()
    await session.execute(
        insert(ProviderMapping)
        .values(instrument_id=tid, provider_name="apifootball", external_id=f"team:{af_team_id}")
        .on_conflict_do_nothing()
    )
    return tid


async def ensure_odds_team(session: AsyncSession, league_code: str, name: str) -> uuid.UUID:
    """Team seen only in The Odds API (e.g. promoted since the last API-Football season).

    It has no rating history, so the Dixon-Coles engine abstains on its fixtures.
    """
    slug = "_".join(normalize_team(name).split()).upper()[:48]
    stmt = (
        insert(Instrument)
        .values(
            domain="SPORTS_TEAM",
            symbol=f"ODDS_{slug}",
            display_name=name,
            asset_class_tier="FOOTBALL",
            metadata_json={"league": league_code, "name": name, "source": "oddsapi"},
        )
        .on_conflict_do_update(index_elements=["domain", "symbol"], set_={"display_name": name})
        .returning(Instrument.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def league_teams(session: AsyncSession, league_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """{display name: team id} for every team that has a fixture in this league."""
    side = (
        select(SportsFixture.home_team_id.label("tid"))
        .where(SportsFixture.league_id == league_id)
        .union(
            select(SportsFixture.away_team_id.label("tid")).where(
                SportsFixture.league_id == league_id
            )
        )
        .subquery()
    )
    rows = await session.execute(
        select(Instrument.display_name, Instrument.id).join(side, side.c.tid == Instrument.id)
    )
    return {name: tid for name, tid in rows.all()}


async def find_fixture(
    session: AsyncSession,
    league_id: uuid.UUID,
    home_id: uuid.UUID,
    away_id: uuid.UUID,
    kickoff: datetime,
    *,
    odds_only: bool = False,
    results_only: bool = False,
    window: timedelta = timedelta(hours=3),
) -> uuid.UUID | None:
    """The same match stored from another source (kick-off times can differ slightly)."""
    q = select(SportsFixture.id).where(
        SportsFixture.league_id == league_id,
        SportsFixture.home_team_id == home_id,
        SportsFixture.away_team_id == away_id,
        SportsFixture.kickoff_at.between(kickoff - window, kickoff + window),
    )
    from_results = or_(
        SportsFixture.metadata_json.has_key("af_fixture_id"),
        SportsFixture.metadata_json.has_key("fd_key"),
    )
    if odds_only:
        q = q.where(~from_results)
    if results_only:
        q = q.where(from_results)
    return (await session.execute(q.limit(1))).scalar_one_or_none()


async def ensure_fd_team(session: AsyncSession, country: str, name: str) -> uuid.UUID:
    """Teams from football-data.co.uk: domain SPORTS_TEAM, country-scoped symbol."""
    from app.providers.footballdata import team_symbol

    stmt = (
        insert(Instrument)
        .values(
            domain="SPORTS_TEAM",
            symbol=team_symbol(country, name),
            display_name=name,
            asset_class_tier="FOOTBALL",
            metadata_json={"country": country, "name": name, "source": "footballdata"},
        )
        .on_conflict_do_update(index_elements=["domain", "symbol"], set_={"display_name": name})
        .returning(Instrument.id)
    )
    return (await session.execute(stmt)).scalar_one()


async def fixture_keys(session: AsyncSession, league_id: uuid.UUID) -> dict[str, uuid.UUID]:
    """{fd_key: fixture id} for one league, so a sync can skip rows it already has."""
    rows = await session.execute(
        select(SportsFixture.metadata_json["fd_key"].astext, SportsFixture.id).where(
            SportsFixture.league_id == league_id, SportsFixture.metadata_json.has_key("fd_key")
        )
    )
    return {k: fid for k, fid in rows.all()}


async def final_fixture_keys(session: AsyncSession, league_id: uuid.UUID) -> set[str]:
    """fd_keys of this league's matches that already have a final result: one query, so a
    sync can skip them without a round trip per match (seasons hold thousands of rows)."""
    rows = await session.execute(
        select(SportsFixture.metadata_json["fd_key"].astext).where(
            SportsFixture.league_id == league_id,
            SportsFixture.metadata_json.has_key("fd_key"),
            SportsFixture.status == "FT",
        )
    )
    return {k for (k,) in rows.all()}


async def fd_teams(session: AsyncSession, country: str | None = None) -> dict[str, uuid.UUID]:
    """{display name: id} of football-data teams, optionally one country's."""
    q = select(Instrument.display_name, Instrument.id).where(
        Instrument.domain == "SPORTS_TEAM", Instrument.symbol.like("FD\\_%")
    )
    if country:
        q = q.where(Instrument.metadata_json["country"].astext == country)
    return {n: i for n, i in (await session.execute(q)).all()}


async def merge_fixture_into(session: AsyncSession, drop: uuid.UUID, keep: uuid.UUID) -> None:
    """Fold a duplicate fixture row into the canonical one: odds snapshots and predictions
    move over (snapshot clashes keep the canonical row's copy), metadata is merged, the
    duplicate is deleted."""
    if drop == keep:
        return
    cols = [c.name for c in SportsOddsSnapshot.__table__.columns if c.name != "fixture_id"]
    moved = select(
        *[SportsOddsSnapshot.__table__.c[c] for c in cols], literal(keep).label("fixture_id")
    ).where(SportsOddsSnapshot.fixture_id == drop)
    await session.execute(
        insert(SportsOddsSnapshot)
        .from_select([*cols, "fixture_id"], moved)
        .on_conflict_do_nothing()
    )
    await session.execute(delete(SportsOddsSnapshot).where(SportsOddsSnapshot.fixture_id == drop))
    for model in (Prediction, PaperSportsBet):  # every table referencing sports_fixtures
        await session.execute(update(model).where(model.fixture_id == drop).values(fixture_id=keep))
    dup, canon = await session.get(SportsFixture, drop), await session.get(SportsFixture, keep)
    if dup is not None and canon is not None:
        canon.metadata_json = {**dup.metadata_json, **canon.metadata_json}
        await session.delete(dup)
    await session.flush()


async def fixture_by_odds_event(session: AsyncSession, event_id: str) -> uuid.UUID | None:
    return (
        await session.execute(
            select(SportsFixture.id).where(
                SportsFixture.metadata_json["odds_event_id"].astext == event_id
            )
        )
    ).scalar_one_or_none()


NATURAL_KEYS = ("af_fixture_id", "fd_key", "odds_event_id")


async def upsert_fixture(session: AsyncSession, row: dict[str, Any]) -> uuid.UUID:
    """Natural key: the first of NATURAL_KEYS present in `row["metadata_json"]`
    (API-Football id, football-data key, or Odds API event id). A fixture from a results
    source adopts a matching Odds-API-only row so the same match is never stored twice."""
    meta = row["metadata_json"]
    key = next(k for k in NATURAL_KEYS if k in meta)
    existing = (
        await session.execute(
            select(SportsFixture.id).where(
                SportsFixture.metadata_json[key].astext == str(meta[key])
            )
        )
    ).scalar_one_or_none()
    if existing is None and key != "odds_event_id":
        existing = await find_fixture(
            session,
            row["league_id"],
            row["home_team_id"],
            row["away_team_id"],
            row["kickoff_at"],
            odds_only=True,
        )
        if existing is not None:
            prev = await session.get(SportsFixture, existing)
            assert prev is not None
            row = {**row, "metadata_json": {**prev.metadata_json, **meta}}
    if existing:
        fx = await session.get(SportsFixture, existing)
        assert fx is not None
        for k, v in row.items():
            setattr(fx, k, v)
        return existing
    fx = SportsFixture(**row)
    session.add(fx)
    await session.flush()
    return fx.id


async def upsert_fixture_stats(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> None:
    if not rows:
        return
    stmt = insert(SportsFixtureStats)
    stmt = stmt.on_conflict_do_update(
        index_elements=["fixture_id", "team_id"],
        set_={c: stmt.excluded[c] for c in rows[0] if c not in ("fixture_id", "team_id")},
    )
    await session.execute(stmt, list(rows))


async def insert_odds(session: AsyncSession, rows: Sequence[dict[str, Any]]) -> int:
    if not rows:
        return 0
    await session.execute(insert(SportsOddsSnapshot).on_conflict_do_nothing(), list(rows))
    return len(rows)


async def upcoming_fixtures(
    session: AsyncSession,
    start: datetime,
    end: datetime,
    league_ids: Sequence[uuid.UUID] | None = None,
) -> list[dict[str, Any]]:
    H, A, L = aliased(Instrument), aliased(Instrument), aliased(Instrument)
    q = (
        select(
            SportsFixture, H.display_name, A.display_name, L.symbol, L.display_name, L.metadata_json
        )
        .join(H, H.id == SportsFixture.home_team_id)
        .join(A, A.id == SportsFixture.away_team_id)
        .join(L, L.id == SportsFixture.league_id)
        .where(
            SportsFixture.kickoff_at >= start,
            SportsFixture.kickoff_at <= end,
            SportsFixture.status.not_in(("PST", "CANC", "FT")),
            L.is_active.is_(True),
        )
        .order_by(SportsFixture.kickoff_at)
    )
    if league_ids:
        q = q.where(SportsFixture.league_id.in_(league_ids))
    out = []
    for fx, hn, an, lcode, lname, lmeta in (await session.execute(q)).all():
        out.append(
            {
                "fixture": fx,
                "home": hn,
                "away": an,
                "league": lcode,
                "league_name": lname,
                "league_country": (lmeta or {}).get("country"),
                "league_priority": int((lmeta or {}).get("odds_priority", 3)),
            }
        )
    return out


async def finished_matches(
    session: AsyncSession, league_id: uuid.UUID, before: datetime, since: datetime
) -> list[tuple[SportsFixture, str, str]]:
    """FT results strictly before `before` (pre-match cut-off) as (fixture, home_sym, away_sym)."""
    H, A = aliased(Instrument), aliased(Instrument)
    q = (
        select(SportsFixture, H.symbol, A.symbol)
        .join(H, H.id == SportsFixture.home_team_id)
        .join(A, A.id == SportsFixture.away_team_id)
        .where(
            SportsFixture.league_id == league_id,
            SportsFixture.status == "FT",
            SportsFixture.kickoff_at < before,
            SportsFixture.kickoff_at >= since,
            SportsFixture.home_score_ft.is_not(None),
        )
        .order_by(SportsFixture.kickoff_at)
    )
    return [(f, h, a) for f, h, a in (await session.execute(q)).all()]


def to_dc_matches(rows: Sequence[tuple[SportsFixture, str, str]], as_of: datetime) -> list[DCMatch]:
    return [
        DCMatch(
            h,
            a,
            int(f.home_score_ft or 0),
            int(f.away_score_ft or 0),
            (as_of - f.kickoff_at).total_seconds() / 86400,
        )
        for f, h, a in rows
    ]


async def team_history(
    session: AsyncSession, team_ids: Sequence[uuid.UUID], before: datetime, limit: int = 40
) -> list[TeamMatch]:
    """Per-team match rows (goals + xG) strictly before `before`."""
    H, A = aliased(Instrument), aliased(Instrument)
    q = (
        select(SportsFixture, H.symbol, A.symbol, SportsFixtureStats)
        .join(H, H.id == SportsFixture.home_team_id)
        .join(A, A.id == SportsFixture.away_team_id)
        .outerjoin(SportsFixtureStats, SportsFixtureStats.fixture_id == SportsFixture.id)
        .where(
            or_(SportsFixture.home_team_id.in_(team_ids), SportsFixture.away_team_id.in_(team_ids)),
            SportsFixture.status == "FT",
            SportsFixture.kickoff_at < before,
        )
        .order_by(SportsFixture.kickoff_at.desc())
        .limit(limit * 4)
    )
    stats: dict[tuple[uuid.UUID, uuid.UUID], SportsFixtureStats] = {}
    fixtures: dict[uuid.UUID, tuple[SportsFixture, str, str]] = {}
    for fx, hs, as_, st in (await session.execute(q)).all():
        fixtures[fx.id] = (fx, hs, as_)
        if st is not None:
            stats[(fx.id, st.team_id)] = st
    out: list[TeamMatch] = []
    for fx, hs, as_ in fixtures.values():
        hst, ast = stats.get((fx.id, fx.home_team_id)), stats.get((fx.id, fx.away_team_id))
        hxg = hst.xg if hst else None
        axg = ast.xg if ast else None
        out.append(
            TeamMatch(
                hs, as_, fx.kickoff_at, True, fx.home_score_ft or 0, fx.away_score_ft or 0, hxg, axg
            )
        )
        out.append(
            TeamMatch(
                as_,
                hs,
                fx.kickoff_at,
                False,
                fx.away_score_ft or 0,
                fx.home_score_ft or 0,
                axg,
                hxg,
            )
        )
    return out


async def latest_odds(
    session: AsyncSession, fixture_id: uuid.UUID, market: str, before: datetime
) -> tuple[list[OddsQuote], datetime | None]:
    """Latest snapshot per (bookmaker, selection) captured before `before`."""
    rows = (
        (
            await session.execute(
                select(SportsOddsSnapshot)
                .where(
                    SportsOddsSnapshot.fixture_id == fixture_id,
                    SportsOddsSnapshot.market_type == market,
                    SportsOddsSnapshot.captured_at <= before,
                )
                .order_by(SportsOddsSnapshot.captured_at.desc())
            )
        )
        .scalars()
        .all()
    )
    seen: dict[tuple[str, str], OddsQuote] = {}
    newest: datetime | None = None
    for r in rows:
        newest = newest or r.captured_at
        seen.setdefault(
            (r.bookmaker, r.selection), OddsQuote(r.bookmaker, r.selection, r.decimal_odds)
        )
    return list(seen.values()), newest


async def fixtures_for_live(
    session: AsyncSession, league_symbols: Sequence[str], start: datetime, end: datetime
) -> Sequence[tuple[SportsFixture, str, str, str]]:
    """(fixture, league symbol, home name, away name) kicking off in [start, end] in the given
    leagues: the candidates live-score matches are linked to."""
    H, A, L = aliased(Instrument), aliased(Instrument), aliased(Instrument)
    q = (
        select(SportsFixture, L.symbol, H.display_name, A.display_name)
        .join(L, L.id == SportsFixture.league_id)
        .join(H, H.id == SportsFixture.home_team_id)
        .join(A, A.id == SportsFixture.away_team_id)
        .where(
            L.symbol.in_(list(league_symbols)),
            SportsFixture.kickoff_at >= start,
            SportsFixture.kickoff_at <= end,
        )
    )
    return [(f, ls, h, a) for f, ls, h, a in (await session.execute(q)).all()]
