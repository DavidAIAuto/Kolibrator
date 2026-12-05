"""Paper portfolios, simulated orders and bets (Phase 5). User routes are owner-scoped."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PaperPortfolio, PaperPositionOrder, PaperSportsBet

LIVE_ORDER_STATUSES = ("OPEN", "PENDING")


async def list_portfolios(session: AsyncSession, user_id: uuid.UUID) -> Sequence[PaperPortfolio]:
    q = (
        select(PaperPortfolio)
        .where(PaperPortfolio.user_id == user_id)
        .order_by(PaperPortfolio.created_at)
    )
    return (await session.execute(q)).scalars().all()


async def count_portfolios(session: AsyncSession, user_id: uuid.UUID) -> int:
    q = select(func.count()).select_from(PaperPortfolio).where(PaperPortfolio.user_id == user_id)
    return int((await session.execute(q)).scalar_one())


async def get_portfolio(
    session: AsyncSession, pid: uuid.UUID, user_id: uuid.UUID, *, lock: bool = False
) -> PaperPortfolio | None:
    """`lock` holds the row until commit, so concurrent orders or bets on one portfolio are
    applied one at a time (no double spend of cash or margin)."""
    q = select(PaperPortfolio).where(PaperPortfolio.id == pid, PaperPortfolio.user_id == user_id)
    if lock:
        q = q.with_for_update()
    return (await session.execute(q)).scalar_one_or_none()


async def orders_for(
    session: AsyncSession, portfolio_id: uuid.UUID, limit: int = 200
) -> Sequence[PaperPositionOrder]:
    q = (
        select(PaperPositionOrder)
        .where(PaperPositionOrder.portfolio_id == portfolio_id)
        .order_by(PaperPositionOrder.opened_at.desc())
        .limit(limit)
    )
    return (await session.execute(q)).scalars().all()


async def get_order(
    session: AsyncSession, order_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[PaperPositionOrder, PaperPortfolio] | None:
    """The order and its portfolio, both locked until commit (closing moves cash)."""
    q = (
        select(PaperPositionOrder, PaperPortfolio)
        .join(PaperPortfolio, PaperPortfolio.id == PaperPositionOrder.portfolio_id)
        .where(PaperPositionOrder.id == order_id, PaperPortfolio.user_id == user_id)
        .with_for_update()
    )
    row = (await session.execute(q)).first()
    return (row[0], row[1]) if row else None


async def live_orders(session: AsyncSession) -> Sequence[PaperPositionOrder]:
    """Every open position and unfilled limit order, across all portfolios (worker)."""
    q = select(PaperPositionOrder).where(PaperPositionOrder.status.in_(LIVE_ORDER_STATUSES))
    return (await session.execute(q)).scalars().all()


async def bets_for(
    session: AsyncSession, portfolio_id: uuid.UUID, limit: int = 200
) -> Sequence[PaperSportsBet]:
    q = (
        select(PaperSportsBet)
        .where(PaperSportsBet.portfolio_id == portfolio_id)
        .order_by(PaperSportsBet.placed_at.desc())
        .limit(limit)
    )
    return (await session.execute(q)).scalars().all()


async def pending_bets(session: AsyncSession) -> Sequence[PaperSportsBet]:
    q = select(PaperSportsBet).where(PaperSportsBet.status == "PENDING")
    return (await session.execute(q)).scalars().all()
