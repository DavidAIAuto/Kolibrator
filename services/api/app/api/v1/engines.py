from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core import ratelimit
from app.db.repositories import market as mrepo
from app.db.repositories import predictions as prepo
from app.db.repositories import sports as srepo
from app.db.session import get_db
from app.schemas.analysis import (
    AnalyzeResponse,
    ChartPayload,
    FixtureOut,
    ForexAnalyzeRequest,
    InstrumentOut,
    SportsAnalyzeRequest,
    StockAnalyzeRequest,
)
from app.services import analysis, universe
from app.services.analysis import AnalysisOutcome

router = APIRouter(tags=["engines"])
DB = Annotated[AsyncSession, Depends(get_db)]

# Market analyses fetch bars from Twelve Data (shared 8/min, 800/day budget) and run the
# models; this keeps one account from exhausting the budget for everyone.
ANALYSES_PER_USER = (40, 3600)


async def _limit(user_id: object) -> None:
    await ratelimit.hit(f"aq:analyze:{user_id}", ANALYSES_PER_USER, what="analyses")


def _response(o: AnalysisOutcome) -> AnalyzeResponse:
    return AnalyzeResponse(
        persisted=o.prediction is not None,
        prediction=prepo.to_response(o.prediction) if o.prediction else None,
        evidence_pack=o.result.evidence_pack(),
        predicted_outcome=o.result.predicted_outcome,
        model_confidence_label=o.result.confidence.label.value,
        expires_at=o.result.expires_at,
        chart=ChartPayload.model_validate(o.chart) if o.chart else None,
    )


@router.post("/engines/forex/analyze", response_model=AnalyzeResponse)
async def forex_analyze(body: ForexAnalyzeRequest, user: CurrentUser, db: DB) -> AnalyzeResponse:
    await _limit(user.id)
    return _response(await analysis.analyze_forex(db, body.symbol, body.horizon, user.id))


@router.post("/engines/stocks/analyze", response_model=AnalyzeResponse)
async def stocks_analyze(body: StockAnalyzeRequest, user: CurrentUser, db: DB) -> AnalyzeResponse:
    await _limit(user.id)
    return _response(await analysis.analyze_stock(db, body.symbol.upper(), body.horizon, user.id))


@router.post("/engines/sports/analyze", response_model=AnalyzeResponse)
async def sports_analyze(body: SportsAnalyzeRequest, user: CurrentUser, db: DB) -> AnalyzeResponse:
    await _limit(user.id)
    return _response(await analysis.analyze_fixture(db, body.fixture_id, user.id))


@router.get("/instruments", response_model=list[InstrumentOut])
async def instruments(
    _: CurrentUser,
    db: DB,
    domain: Annotated[str, Query(pattern="^(FOREX|STOCK|SPORTS_LEAGUE)$")],
    q: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[InstrumentOut]:
    """Without `q`: the core watchlist (all competitions for SPORTS_LEAGUE). With `q`: a
    search over the full listing (≈6k stocks, ≈290 FX pairs)."""
    if q and q.strip():
        found = await mrepo.search_instruments(db, domain, q, limit)
    elif domain == "SPORTS_LEAGUE":
        found = await mrepo.list_instruments(db, domain)
    else:
        found = await universe.core_instruments(db, domain)
    return [
        InstrumentOut(
            id=i.id,
            domain=i.domain,
            symbol=i.symbol,
            display_name=i.display_name,
            asset_class_tier=i.asset_class_tier,
        )
        for i in found
    ]


@router.get("/sports/fixtures", response_model=list[FixtureOut])
async def fixtures(
    _: CurrentUser, db: DB, days: Annotated[int, Query(ge=1, le=14)] = 7
) -> list[FixtureOut]:
    now = datetime.now(UTC)
    rows = await srepo.upcoming_fixtures(db, now, now + timedelta(days=days))
    return [
        FixtureOut(
            id=r["fixture"].id,
            league=r["league"],
            league_name=r["league_name"],
            league_country=r["league_country"],
            league_priority=r["league_priority"],
            home=r["home"],
            away=r["away"],
            kickoff_at=r["fixture"].kickoff_at,
            status=r["fixture"].status,
            lineup_confirmed=r["fixture"].lineup_confirmed,
        )
        for r in rows
    ]
