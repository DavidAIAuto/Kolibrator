"""Watchlists, their items and rules, and the alert log (Phase 4). Every user-facing query
is scoped by owner."""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.db.models import (
    AlertLog,
    Instrument,
    MarketOHLCV,
    NotificationPreference,
    Prediction,
    Watchlist,
    WatchlistItem,
)
from app.db.repositories.predictions import visible_to

IN_APP = "IN_APP"


# ------------------------------------------------------------------ watchlists
async def list_watchlists(session: AsyncSession, user_id: uuid.UUID) -> Sequence[Watchlist]:
    q = (
        select(Watchlist)
        .where(Watchlist.user_id == user_id)
        .options(selectinload(Watchlist.items))
        .order_by(Watchlist.created_at)
    )
    return (await session.execute(q)).scalars().all()


async def get_watchlist(
    session: AsyncSession, wid: uuid.UUID, user_id: uuid.UUID
) -> Watchlist | None:
    q = (
        select(Watchlist)
        .where(Watchlist.id == wid, Watchlist.user_id == user_id)
        .options(selectinload(Watchlist.items))
    )
    return (await session.execute(q)).scalar_one_or_none()


async def count_watchlists(session: AsyncSession, user_id: uuid.UUID) -> int:
    q = select(func.count()).select_from(Watchlist).where(Watchlist.user_id == user_id)
    return int((await session.execute(q)).scalar_one())


async def get_item(
    session: AsyncSession, wid: uuid.UUID, item_id: uuid.UUID, user_id: uuid.UUID
) -> WatchlistItem | None:
    q = (
        select(WatchlistItem)
        .join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id)
        .where(
            WatchlistItem.id == item_id,
            WatchlistItem.watchlist_id == wid,
            Watchlist.user_id == user_id,
        )
    )
    return (await session.execute(q)).scalar_one_or_none()


async def instruments_by_id(
    session: AsyncSession, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Instrument]:
    if not ids:
        return {}
    rows = (await session.execute(select(Instrument).where(Instrument.id.in_(ids)))).scalars()
    return {i.id: i for i in rows}


async def latest_price(
    session: AsyncSession, instrument_id: uuid.UUID
) -> tuple[float, datetime] | None:
    """Close of the most recent bar on any timeframe (the freshest price we hold)."""
    row = (
        await session.execute(
            select(MarketOHLCV.close, MarketOHLCV.time)
            .where(MarketOHLCV.instrument_id == instrument_id)
            .order_by(MarketOHLCV.time.desc())
            .limit(1)
        )
    ).first()
    return (float(row[0]), row[1]) if row else None


async def latest_prediction(
    session: AsyncSession, instrument_id: uuid.UUID, user_id: uuid.UUID
) -> Prediction | None:
    q = (
        select(Prediction)
        .where(Prediction.instrument_id == instrument_id, visible_to(user_id))
        .order_by(Prediction.created_at.desc())
        .limit(1)
    )
    return (await session.execute(q)).scalar_one_or_none()


async def predictions_since(
    session: AsyncSession, instrument_id: uuid.UUID, user_id: uuid.UUID, since: datetime
) -> Sequence[Prediction]:
    q = (
        select(Prediction)
        .where(
            Prediction.instrument_id == instrument_id,
            visible_to(user_id),
            Prediction.created_at > since,
        )
        .order_by(Prediction.created_at)
    )
    return (await session.execute(q)).scalars().all()


async def items_with_rules(
    session: AsyncSession,
) -> Sequence[tuple[WatchlistItem, uuid.UUID, Instrument]]:
    """Every watchlist item that has at least one rule, with its owner and instrument."""
    q = (
        select(WatchlistItem, Watchlist.user_id, Instrument)
        .join(Watchlist, Watchlist.id == WatchlistItem.watchlist_id)
        .join(Instrument, Instrument.id == WatchlistItem.instrument_id)
        .where(func.jsonb_array_length(WatchlistItem.alert_rules_json["rules"]) > 0)
    )
    return [(i, u, inst) for i, u, inst in (await session.execute(q)).all()]


async def watched_instruments(session: AsyncSession) -> Sequence[Instrument]:
    q = (
        select(Instrument)
        .where(Instrument.id.in_(select(WatchlistItem.instrument_id).distinct()))
        .order_by(Instrument.symbol)
    )
    return (await session.execute(q)).scalars().all()


# ------------------------------------------------------------------ preferences
async def get_prefs(session: AsyncSession, user_id: uuid.UUID) -> NotificationPreference:
    """The user's preferences, created with defaults if missing (older accounts)."""
    p = await session.get(NotificationPreference, user_id)
    if p is None:
        p = NotificationPreference(user_id=user_id)
        session.add(p)
        await session.flush()
        await session.refresh(p)
    return p


async def prefs_by_link_token(session: AsyncSession, token: str) -> NotificationPreference | None:
    q = select(NotificationPreference).where(NotificationPreference.telegram_link_token == token)
    return (await session.execute(q)).scalar_one_or_none()


# ------------------------------------------------------------------ alert log
async def add_alert(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    channel: str,
    title: str,
    payload: dict[str, Any],
    prediction_id: uuid.UUID | None = None,
) -> AlertLog:
    row = AlertLog(
        user_id=user_id,
        channel=channel,
        title=title[:160],
        payload_json=payload,
        prediction_id=prediction_id,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def list_alerts(
    session: AsyncSession, user_id: uuid.UUID, limit: int = 30, before: datetime | None = None
) -> Sequence[AlertLog]:
    q = (
        select(AlertLog)
        .where(AlertLog.user_id == user_id, AlertLog.channel == IN_APP)
        .order_by(AlertLog.delivered_at.desc())
        .limit(limit)
    )
    if before is not None:
        q = q.where(AlertLog.delivered_at < before)
    return (await session.execute(q)).scalars().all()


async def unread_count(session: AsyncSession, user_id: uuid.UUID) -> int:
    q = (
        select(func.count())
        .select_from(AlertLog)
        .where(AlertLog.user_id == user_id, AlertLog.channel == IN_APP, AlertLog.read_at.is_(None))
    )
    return int((await session.execute(q)).scalar_one())


async def mark_read(
    session: AsyncSession, user_id: uuid.UUID, alert_id: uuid.UUID | None, now: datetime
) -> int:
    """Mark one alert (or all when `alert_id` is None) as read; returns rows changed."""
    q = (
        update(AlertLog)
        .where(AlertLog.user_id == user_id, AlertLog.read_at.is_(None))
        .values(read_at=now)
    )
    if alert_id is not None:
        q = q.where(AlertLog.id == alert_id)
    res = await session.execute(q)
    return int(getattr(res, "rowcount", 0) or 0)


async def delete_watchlist(session: AsyncSession, wid: uuid.UUID, user_id: uuid.UUID) -> int:
    res = await session.execute(
        delete(Watchlist).where(Watchlist.id == wid, Watchlist.user_id == user_id)
    )
    return int(getattr(res, "rowcount", 0) or 0)


async def latest_system_forecast(
    session: AsyncSession, instrument_id: uuid.UUID, horizon: str
) -> datetime | None:
    """When the worker last forecast this instrument and horizon (system-owned rows)."""
    q = select(func.max(Prediction.created_at)).where(
        Prediction.instrument_id == instrument_id,
        Prediction.horizon == horizon,
        Prediction.user_id.is_(None),
    )
    return (await session.execute(q)).scalar_one_or_none()
