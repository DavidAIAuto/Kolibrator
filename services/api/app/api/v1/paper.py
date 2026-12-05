"""Paper trading and betting (Phase 5). Simulated ledgers only; every route is owner-scoped."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import CurrentUser
from app.core.exceptions import AppError, NotFoundError
from app.db.models import Instrument, PaperPortfolio
from app.db.repositories import paper as prepo
from app.db.session import get_db
from app.paper_trading import service as svc
from app.schemas.paper import (
    BetOut,
    BetQuote,
    BetQuoteRequest,
    BetRequest,
    OrderOut,
    OrderPreview,
    OrderRequest,
    PortfolioCreate,
    PortfolioDetail,
    PortfolioSummary,
)

router = APIRouter(prefix="/paper", tags=["paper-trading"])
DB = Annotated[AsyncSession, Depends(get_db)]

MAX_PORTFOLIOS = 10


async def _owned(
    db: AsyncSession, pid: uuid.UUID, user_id: uuid.UUID, *, lock: bool = False
) -> PaperPortfolio:
    pf = await prepo.get_portfolio(db, pid, user_id, lock=lock)
    if pf is None:
        raise NotFoundError("Portfolio not found")
    return pf


@router.get("/portfolios", response_model=list[PortfolioSummary])
async def list_portfolios(user: CurrentUser, db: DB) -> list[PortfolioSummary]:
    return [(await svc.summarize(db, pf))[0] for pf in await prepo.list_portfolios(db, user.id)]


@router.post("/portfolios", response_model=PortfolioSummary, status_code=status.HTTP_201_CREATED)
async def create_portfolio(body: PortfolioCreate, user: CurrentUser, db: DB) -> PortfolioSummary:
    if await prepo.count_portfolios(db, user.id) >= MAX_PORTFOLIOS:
        raise AppError(f"You can have up to {MAX_PORTFOLIOS} paper portfolios")
    pf = PaperPortfolio(
        user_id=user.id,
        domain_group=body.domain_group,
        name=body.name.strip(),
        starting_capital=body.starting_capital,
        current_cash=body.starting_capital,
    )
    db.add(pf)
    await db.flush()
    await db.refresh(pf)
    await db.commit()
    return (await svc.summarize(db, pf))[0]


@router.get("/portfolios/{portfolio_id}", response_model=PortfolioDetail)
async def get_portfolio(portfolio_id: uuid.UUID, user: CurrentUser, db: DB) -> PortfolioDetail:
    pf = await _owned(db, portfolio_id, user.id)
    summary, marked, bets = await svc.summarize(db, pf)
    return PortfolioDetail(
        summary=summary,
        orders=[svc.order_out(m) for m in marked],
        bets=[await svc.bet_out(db, b) for b in bets],
        equity=svc.equity_curve(
            pf, [m.order for m in marked], bets, summary.equity, datetime.now(UTC)
        ),
    )


@router.delete("/portfolios/{portfolio_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_portfolio(portfolio_id: uuid.UUID, user: CurrentUser, db: DB) -> Response:
    pf = await _owned(db, portfolio_id, user.id)
    await db.delete(pf)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/portfolios/{portfolio_id}/orders/preview", response_model=OrderPreview)
async def preview_order(
    portfolio_id: uuid.UUID, body: OrderRequest, user: CurrentUser, db: DB
) -> OrderPreview:
    """Costs and margin for an order, from the stored price (no provider call)."""
    pf = await _owned(db, portfolio_id, user.id)
    return (await svc.preview(db, pf, body, fresh=False))[0]


@router.post(
    "/portfolios/{portfolio_id}/orders",
    response_model=OrderOut,
    status_code=status.HTTP_201_CREATED,
)
async def place_order(
    portfolio_id: uuid.UUID, body: OrderRequest, user: CurrentUser, db: DB
) -> OrderOut:
    await _owned(db, portfolio_id, user.id)  # 404 before spending a provider call
    await svc.warm_price(db, body.domain, body.symbol)
    pf = await _owned(db, portfolio_id, user.id, lock=True)
    return await svc.place_order(db, pf, body, user.id)


@router.post("/orders/{order_id}/close", response_model=OrderOut)
async def close_order(order_id: uuid.UUID, user: CurrentUser, db: DB) -> OrderOut:
    """Close an open position at the current price, or cancel an unfilled limit order."""
    found = await prepo.get_order(db, order_id, user.id)
    if found is None:
        raise NotFoundError("Order not found")
    if found[0].status == "OPEN":
        inst = await db.get(Instrument, found[0].instrument_id)
        await db.commit()  # release the row before the price fetch (it commits anyway)
        if inst is not None:
            await svc.warm_price(db, inst.domain, inst.symbol)
        found = await prepo.get_order(db, order_id, user.id)  # lock again, re-read status
        if found is None:
            raise NotFoundError("Order not found")
    order, pf = found
    return await svc.close_order(db, order, pf)


@router.post("/portfolios/{portfolio_id}/bets/quote", response_model=BetQuote)
async def quote_bet(
    portfolio_id: uuid.UUID, body: BetQuoteRequest, user: CurrentUser, db: DB
) -> BetQuote:
    pf = await _owned(db, portfolio_id, user.id)
    return await svc.bet_quote(db, pf, body, user.id)


@router.post(
    "/portfolios/{portfolio_id}/bets", response_model=BetOut, status_code=status.HTTP_201_CREATED
)
async def place_bet(portfolio_id: uuid.UUID, body: BetRequest, user: CurrentUser, db: DB) -> BetOut:
    pf = await _owned(db, portfolio_id, user.id, lock=True)
    b = await svc.place_bet(db, pf, body, user.id)
    return await svc.bet_out(db, b)
