"""Fixtures, stats, odds snapshots and team identity persistence."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.models import (
    Instrument,
    ProviderMapping,
    SportsFixture,
    SportsFixtureStats,
    SportsOddsSnapshot,
)
from app.engines.sports.devig import OddsQuote
from app.engines.sports.dixon_coles import DCMatch
from app.engines.sports.features import TeamMatch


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


async def upsert_fixture(session: AsyncSession, row: dict[str, Any]) -> uuid.UUID:
    """`row["metadata_json"]["af_fixture_id"]` is the natural key."""
    af_id = str(row["metadata_json"]["af_fixture_id"])
    existing = (
        await session.execute(
            select(SportsFixture.id).where(
                SportsFixture.metadata_json["af_fixture_id"].astext == af_id
            )
        )
    ).scalar_one_or_none()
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
        select(SportsFixture, H.display_name, A.display_name, L.symbol, L.display_name)
        .join(H, H.id == SportsFixture.home_team_id)
        .join(A, A.id == SportsFixture.away_team_id)
        .join(L, L.id == SportsFixture.league_id)
        .where(SportsFixture.kickoff_at >= start, SportsFixture.kickoff_at <= end)
        .order_by(SportsFixture.kickoff_at)
    )
    if league_ids:
        q = q.where(SportsFixture.league_id.in_(league_ids))
    out = []
    for fx, hn, an, lcode, lname in (await session.execute(q)).all():
        out.append({"fixture": fx, "home": hn, "away": an, "league": lcode, "league_name": lname})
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
