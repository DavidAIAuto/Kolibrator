"""Grade expired predictions (Phase 3). Called by the `grade_predictions` worker job.

Bars come from Postgres first. The core instruments are kept warm by the market sync, so
they almost never need a provider call. Other instruments may need fresh bars; at most
`max_fetches` provider calls are made per run to protect the Twelve Data budget, and the
rest are retried on later runs.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import get_logger
from app.db.models import Instrument, Prediction, SportsFixture
from app.db.repositories import evaluation as erepo
from app.db.repositories import market as mrepo
from app.evaluation.grader import (
    FixtureResult,
    Grade,
    GradeInput,
    grade_forex,
    grade_sports,
    grade_stock,
)
from app.services import data_sync as ds

log = get_logger(__name__)


def grade_input(p: Prediction) -> GradeInput:
    return GradeInput(
        domain=p.domain,
        horizon=p.horizon,
        predicted_outcome=p.predicted_outcome,
        probabilities=p.probabilities_json,
        domain_metrics=(p.evidence_pack_json or {}).get("domain_metrics", {}),
        expected_range=p.expected_range_json,
        expires_at=p.expires_at,
        abstained=p.abstained,
    )


def bar_timeframe(p: Prediction) -> str | None:
    if p.domain == "FOREX":
        return p.horizon
    if p.domain == "STOCK":
        return "1d"
    return None


class _BarCache:
    def __init__(self, session: AsyncSession, max_fetches: int) -> None:
        self.s = session
        self.fetches_left = max_fetches
        self._db: dict[tuple[uuid.UUID, str], pd.DataFrame] = {}
        self._fetched: set[tuple[uuid.UUID, str]] = set()

    async def from_db(self, inst_id: uuid.UUID, tf: str) -> pd.DataFrame:
        key = (inst_id, tf)
        if key not in self._db:
            self._db[key] = await mrepo.load_ohlcv(self.s, inst_id, tf, limit=3000)
        return self._db[key]

    async def refresh(self, inst: Instrument, tf: str) -> pd.DataFrame | None:
        key = (inst.id, tf)
        if key in self._fetched or self.fetches_left <= 0:
            return None
        self.fetches_left -= 1
        self._fetched.add(key)
        await ds.fetch_bars(self.s, inst, tf, limit=300)
        self._db.pop(key, None)
        return await self.from_db(inst.id, tf)


@dataclass(frozen=True)
class _Due:
    """Plain snapshot of a due prediction. Taken before any I/O: a provider fetch commits
    the session, which expires loaded ORM rows (reading them afterwards would fail)."""

    id: uuid.UUID
    domain: str
    instrument_id: uuid.UUID | None
    fixture_id: uuid.UUID | None
    timeframe: str | None
    grade: GradeInput


def _snapshot(p: Prediction) -> _Due:
    return _Due(p.id, p.domain, p.instrument_id, p.fixture_id, bar_timeframe(p), grade_input(p))


async def _grade_one(
    session: AsyncSession, d: _Due, cache: _BarCache, now: datetime
) -> Grade | None:
    g = d.grade
    if d.domain == "SPORTS":
        if d.fixture_id is None:
            return None
        fx = await session.get(SportsFixture, d.fixture_id)
        if fx is None:
            return None
        return grade_sports(g, FixtureResult(fx.status, fx.home_score_ft, fx.away_score_ft))

    tf = d.timeframe
    if tf is None or d.instrument_id is None:
        return None
    grade = grade_forex if d.domain == "FOREX" else grade_stock
    result = grade(g, await cache.from_db(d.instrument_id, tf), now)
    if result is None:
        inst = await session.get(Instrument, d.instrument_id)
        if inst is not None:
            fresh = await cache.refresh(inst, tf)
            if fresh is not None:
                result = grade(g, fresh, now)
    return result


async def grade_due(
    session: AsyncSession, *, now: datetime | None = None, max_fetches: int = 3
) -> dict[str, int]:
    now = now or datetime.now(UTC)
    cache = _BarCache(session, max_fetches)
    graded = pending = 0
    due = [_snapshot(p) for p in await erepo.due_for_grading(session, now)]
    for d in due:
        try:
            g = await _grade_one(session, d, cache, now)
        except Exception as exc:  # one bad row must not stop the run
            log.warning("grade_failed", prediction_id=str(d.id), error=str(exc))
            await session.rollback()
            g = None
        if g is None:
            pending += 1
            continue
        await erepo.save_evaluation(session, d.id, g)
        await session.commit()
        graded += 1
    return {"graded": graded, "pending": pending, "fetched": max_fetches - cache.fetches_left}
