"""Instruments, OHLCV, fundamentals and economic events persistence."""

import uuid
from collections.abc import Sequence
from datetime import date, datetime

import pandas as pd
from sqlalchemy import case, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    EconomicEvent,
    Instrument,
    MarketOHLCV,
    ProviderMapping,
    StockFundamental,
)
from app.engines.stocks.fundamentals import point_in_time_query
from app.schemas.market import EconomicEventIn, FundamentalSnapshot, OHLCVBundle


async def get_instrument(session: AsyncSession, domain: str, symbol: str) -> Instrument | None:
    return (
        await session.execute(
            select(Instrument).where(Instrument.domain == domain, Instrument.symbol == symbol)
        )
    ).scalar_one_or_none()


async def list_instruments(session: AsyncSession, domain: str) -> Sequence[Instrument]:
    return (
        (
            await session.execute(
                select(Instrument)
                .where(Instrument.domain == domain, Instrument.is_active.is_(True))
                .order_by(Instrument.asset_class_tier, Instrument.symbol)
            )
        )
        .scalars()
        .all()
    )


async def instruments_with_fundamentals(session: AsyncSession) -> Sequence[Instrument]:
    has = select(StockFundamental.instrument_id).distinct().subquery()
    return (
        (
            await session.execute(
                select(Instrument)
                .join(has, has.c.instrument_id == Instrument.id)
                .where(Instrument.is_active.is_(True))
            )
        )
        .scalars()
        .all()
    )


async def search_instruments(
    session: AsyncSession, domain: str, q: str, limit: int = 50
) -> Sequence[Instrument]:
    """Symbol prefix matches first, then name matches. `q` is matched literally."""
    term = q.strip().upper()
    esc = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rank = case(
        (func.upper(Instrument.symbol) == term, 0),
        (func.upper(Instrument.symbol).like(f"{esc}%", escape="\\"), 1),
        else_=2,
    )
    return (
        (
            await session.execute(
                select(Instrument)
                .where(
                    Instrument.domain == domain,
                    Instrument.is_active.is_(True),
                    or_(
                        func.upper(Instrument.symbol).like(f"{esc}%", escape="\\"),
                        func.upper(Instrument.display_name).like(f"%{esc}%", escape="\\"),
                    ),
                )
                .order_by(rank, func.length(Instrument.symbol), Instrument.symbol)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


async def external_id(session: AsyncSession, instrument_id: uuid.UUID, provider: str) -> str | None:
    return (
        await session.execute(
            select(ProviderMapping.external_id).where(
                ProviderMapping.instrument_id == instrument_id,
                ProviderMapping.provider_name == provider,
            )
        )
    ).scalar_one_or_none()


async def upsert_ohlcv(session: AsyncSession, instrument_id: uuid.UUID, b: OHLCVBundle) -> int:
    if not b.bars:
        return 0
    rows = [
        {
            "time": bar.time,
            "instrument_id": instrument_id,
            "timeframe": b.timeframe,
            "open": bar.open,
            "high": bar.high,
            "low": bar.low,
            "close": bar.close,
            "volume": bar.volume or 0.0,
            "is_tick_volume": b.is_tick_volume,
            "provider": b.provider,
            "is_delayed": b.is_delayed,
            "fetched_at": b.fetched_at,
        }
        for bar in b.bars
    ]
    stmt = insert(MarketOHLCV)
    stmt = stmt.on_conflict_do_update(
        index_elements=["time", "instrument_id", "timeframe"],
        set_={
            c: stmt.excluded[c]
            for c in (
                "open",
                "high",
                "low",
                "close",
                "volume",
                "fetched_at",
                "is_delayed",
                "provider",
            )
        },
    )
    for i in range(0, len(rows), 1000):
        await session.execute(stmt, rows[i : i + 1000])
    return len(rows)


async def load_ohlcv(
    session: AsyncSession,
    instrument_id: uuid.UUID,
    timeframe: str,
    limit: int = 2000,
    until: datetime | None = None,
) -> pd.DataFrame:
    q = select(
        MarketOHLCV.time,
        MarketOHLCV.open,
        MarketOHLCV.high,
        MarketOHLCV.low,
        MarketOHLCV.close,
        MarketOHLCV.volume,
        MarketOHLCV.fetched_at,
    ).where(MarketOHLCV.instrument_id == instrument_id, MarketOHLCV.timeframe == timeframe)
    if until is not None:
        q = q.where(MarketOHLCV.time <= until)
    rows = (await session.execute(q.order_by(MarketOHLCV.time.desc()).limit(limit))).all()
    df = pd.DataFrame(
        rows, columns=["time", "open", "high", "low", "close", "volume", "fetched_at"]
    )
    if df.empty:  # keep a tz-aware index so downstream time comparisons stay valid
        return df.drop(columns="time").set_index(pd.DatetimeIndex([], tz="UTC", name="time"))
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df.sort_values("time").set_index("time")


async def upsert_fundamentals(
    session: AsyncSession, instrument_id: uuid.UUID, snaps: Sequence[FundamentalSnapshot]
) -> int:
    if not snaps:
        return 0
    rows = [
        {
            "instrument_id": instrument_id,
            **s.model_dump(exclude={"raw_metrics"}),
            "raw_metrics_json": s.raw_metrics,
        }
        for s in snaps
    ]
    stmt = insert(StockFundamental)
    stmt = stmt.on_conflict_do_update(
        index_elements=["instrument_id", "period_end", "period_type"],
        set_={
            c: stmt.excluded[c]
            for c in rows[0]
            if c not in ("instrument_id", "period_end", "period_type")
        },
    )
    await session.execute(stmt, rows)
    return len(rows)


async def load_fundamentals_pit(
    session: AsyncSession, instrument_id: uuid.UUID, as_of: date
) -> list[FundamentalSnapshot]:
    rows = (await session.execute(point_in_time_query(instrument_id, as_of))).scalars().all()
    return [
        FundamentalSnapshot(
            period_end=r.period_end,
            filing_date=r.filing_date,
            period_type=r.period_type,
            revenue=r.revenue,
            net_income=r.net_income,
            eps_diluted=r.eps_diluted,
            free_cash_flow=r.free_cash_flow,
            total_debt=r.total_debt,
            total_equity=r.total_equity,
            pe_ratio=r.pe_ratio,
            ev_to_ebitda=r.ev_to_ebitda,
            dividend_yield=r.dividend_yield,
            market_cap=r.market_cap,
            raw_metrics=r.raw_metrics_json,
        )
        for r in rows
    ]


async def upsert_economic_events(session: AsyncSession, events: Sequence[EconomicEventIn]) -> int:
    rows = [e.model_dump() for e in events if e.external_id]
    if not rows:
        return 0
    stmt = insert(EconomicEvent)
    stmt = stmt.on_conflict_do_update(
        index_elements=["external_id"],
        set_={
            c: stmt.excluded[c]
            for c in ("actual_val", "forecast_val", "previous_val", "scheduled_at", "impact_level")
        },
    )
    await session.execute(stmt, rows)
    return len(rows)


async def economic_events_between(
    session: AsyncSession, currencies: Sequence[str], start: datetime, end: datetime
) -> Sequence[EconomicEvent]:
    return (
        (
            await session.execute(
                select(EconomicEvent)
                .where(
                    EconomicEvent.currency.in_(list(currencies)),
                    EconomicEvent.scheduled_at >= start,
                    EconomicEvent.scheduled_at <= end,
                )
                .order_by(EconomicEvent.scheduled_at)
            )
        )
        .scalars()
        .all()
    )
