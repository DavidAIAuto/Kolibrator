"""Watchlists and per-item alert rules (Phase 4). Every route is owner-scoped."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts.service import parse_rules
from app.api.deps import CurrentUser
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.db.models import Instrument, Watchlist, WatchlistItem
from app.db.repositories import market as mrepo
from app.db.repositories import watchlists as wrepo
from app.db.session import get_db
from app.schemas.alerts import (
    LatestPrediction,
    RulesUpdate,
    WatchlistCreate,
    WatchlistItemCreate,
    WatchlistItemOut,
    WatchlistOut,
)

router = APIRouter(prefix="/watchlists", tags=["watchlists"])
DB = Annotated[AsyncSession, Depends(get_db)]

MAX_WATCHLISTS = 20
MAX_ITEMS = 50


async def _item_out(
    db: AsyncSession, item: WatchlistItem, inst: Instrument, user_id: uuid.UUID
) -> WatchlistItemOut:
    price = await wrepo.latest_price(db, inst.id)
    p = await wrepo.latest_prediction(db, inst.id, user_id)
    return WatchlistItemOut(
        id=item.id,
        instrument_id=inst.id,
        domain=inst.domain,
        symbol=inst.symbol,
        display_name=inst.display_name,
        rules=parse_rules(item.alert_rules_json),
        last_price=price[0] if price else None,
        last_price_at=price[1] if price else None,
        latest_prediction=(
            LatestPrediction(
                id=p.id,
                horizon=p.horizon,
                predicted_outcome=p.predicted_outcome,
                top_probability=max(p.probabilities_json.values())
                if p.probabilities_json
                else None,
                model_confidence_label=p.model_confidence_label,
                abstained=p.abstained,
                created_at=p.created_at,
            )
            if p
            else None
        ),
    )


async def _out(db: AsyncSession, w: Watchlist, user_id: uuid.UUID) -> WatchlistOut:
    insts = await wrepo.instruments_by_id(db, [i.instrument_id for i in w.items])
    items = [
        await _item_out(db, i, insts[i.instrument_id], user_id)
        for i in w.items
        if i.instrument_id in insts
    ]
    items.sort(key=lambda x: x.symbol)
    return WatchlistOut(id=w.id, name=w.name, created_at=w.created_at, items=items)


async def _owned(db: AsyncSession, wid: uuid.UUID, user_id: uuid.UUID) -> Watchlist:
    w = await wrepo.get_watchlist(db, wid, user_id)
    if w is None:
        raise NotFoundError("Watchlist not found")
    return w


@router.get("", response_model=list[WatchlistOut])
async def list_watchlists(user: CurrentUser, db: DB) -> list[WatchlistOut]:
    return [await _out(db, w, user.id) for w in await wrepo.list_watchlists(db, user.id)]


@router.post("", response_model=WatchlistOut, status_code=status.HTTP_201_CREATED)
async def create_watchlist(body: WatchlistCreate, user: CurrentUser, db: DB) -> WatchlistOut:
    if await wrepo.count_watchlists(db, user.id) >= MAX_WATCHLISTS:
        raise AppError(f"You can have up to {MAX_WATCHLISTS} watchlists")
    w = Watchlist(user_id=user.id, name=body.name.strip())
    db.add(w)
    await db.commit()
    return await _out(db, await _owned(db, w.id, user.id), user.id)


@router.patch("/{watchlist_id}", response_model=WatchlistOut)
async def rename_watchlist(
    watchlist_id: uuid.UUID, body: WatchlistCreate, user: CurrentUser, db: DB
) -> WatchlistOut:
    w = await _owned(db, watchlist_id, user.id)
    w.name = body.name.strip()
    await db.commit()
    return await _out(db, w, user.id)


@router.delete("/{watchlist_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_watchlist(watchlist_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    if not await wrepo.delete_watchlist(db, watchlist_id, user.id):
        raise NotFoundError("Watchlist not found")
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{watchlist_id}/items", response_model=WatchlistItemOut, status_code=status.HTTP_201_CREATED
)
async def add_item(
    watchlist_id: uuid.UUID, body: WatchlistItemCreate, user: CurrentUser, db: DB
) -> WatchlistItemOut:
    w = await _owned(db, watchlist_id, user.id)
    if len(w.items) >= MAX_ITEMS:
        raise AppError(f"A watchlist holds up to {MAX_ITEMS} instruments")
    inst = await mrepo.get_instrument(db, body.domain, body.symbol.strip().upper())
    if inst is None:
        raise NotFoundError(f"Unknown {body.domain.lower()} symbol {body.symbol}")
    symbol = inst.symbol  # read now: a rollback below expires loaded objects
    if any(i.instrument_id == inst.id for i in w.items):
        raise ConflictError(f"{symbol} is already on this watchlist")
    item = WatchlistItem(watchlist_id=w.id, instrument_id=inst.id, alert_rules_json={"rules": []})
    db.add(item)
    try:
        await db.flush()
        await db.commit()
    except IntegrityError as exc:  # a concurrent add of the same instrument
        await db.rollback()
        raise ConflictError(f"{symbol} is already on this watchlist") from exc
    return await _item_out(db, item, inst, user.id)


@router.delete("/{watchlist_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_item(
    watchlist_id: uuid.UUID, item_id: uuid.UUID, user: CurrentUser, db: DB
) -> Response:
    item = await wrepo.get_item(db, watchlist_id, item_id, user.id)
    if item is None:
        raise NotFoundError("Item not found")
    await db.delete(item)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put("/{watchlist_id}/items/{item_id}/rules", response_model=WatchlistItemOut)
async def set_rules(
    watchlist_id: uuid.UUID, item_id: uuid.UUID, body: RulesUpdate, user: CurrentUser, db: DB
) -> WatchlistItemOut:
    item = await wrepo.get_item(db, watchlist_id, item_id, user.id)
    if item is None:
        raise NotFoundError("Item not found")
    inst = await db.get(Instrument, item.instrument_id)
    if inst is None:
        raise NotFoundError("Instrument not found")
    if inst.domain != "FOREX" and any(r.type == "EVENT_IMMINENT" for r in body.rules):
        raise AppError("Economic-event alerts are only available for currency pairs")
    ids = [r.id for r in body.rules]
    if len(ids) != len(set(ids)):
        raise AppError("Rule ids must be unique")
    item.alert_rules_json = {"rules": [r.model_dump(mode="json") for r in body.rules]}
    await db.commit()
    return await _item_out(db, item, inst, user.id)
