"""Paper trading and betting orchestration (Phase 5): prices, fills, marks, settlement and
the equity curve. Simulated ledgers only; nothing here talks to a broker or bookmaker.

Accounting, all in USD:
- cash falls by the commission when a position opens; on close it moves by the gross
  price P&L (spread and slippage are already inside the fill prices) minus the closing
  commission. `realized_pnl` is stored net of both commissions.
- equity = cash + unrealised P&L of open positions (+ stakes of unsettled bets).
- margin: open notional / leverage (FX 30, stocks 1) must stay within equity.

Budget: placing an order fetches one fresh price; listing portfolios only reads Postgres.
The worker fetches bars for at most one instrument with live orders per run.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pandas as pd
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.core.logging import get_logger
from app.db.models import (
    Instrument,
    PaperPortfolio,
    PaperPositionOrder,
    PaperSportsBet,
    Prediction,
    SportsFixture,
)
from app.db.repositories import market as mrepo
from app.db.repositories import paper as prepo
from app.db.repositories import predictions as predrepo
from app.db.repositories import sports as srepo
from app.db.repositories import watchlists as wrepo
from app.engines.sports.engine import SHARP_BOOKMAKER
from app.paper_trading import betting as bet
from app.paper_trading import execution as ex
from app.schemas.paper import (
    BetOut,
    BetQuote,
    BetQuoteRequest,
    BetRequest,
    BookPrice,
    EquityPoint,
    OrderOut,
    OrderPreview,
    OrderRequest,
    PortfolioSummary,
)
from app.services import data_sync as ds

log = get_logger(__name__)

PRICE_MAX_AGE = {"FOREX": timedelta(days=4), "STOCK": timedelta(days=5)}  # weekends
BAR_TF = {"FOREX": "1h", "STOCK": "1d"}
SYNTHETIC_BOOKS = {"market_avg", "market_max"}


def _side(s: str) -> ex.Side:
    return "BUY" if s == "BUY" else "SELL"


# ------------------------------------------------------------------ prices
@dataclass(frozen=True)
class Priced:
    inst: Instrument
    mid: float
    at: datetime
    friction: ex.Friction
    usd: float  # quote currency → USD multiplier


def _meta(inst: Instrument) -> tuple[str, str, float]:
    md = inst.metadata_json or {}
    if inst.domain == "FOREX":
        return (
            str(md.get("base_ccy", inst.symbol[:3])),
            str(md.get("quote_ccy", inst.symbol[-3:])),
            float(md.get("pip_size", 0.0001)),
        )
    return inst.symbol, "USD", 0.01


async def _usd_rate(session: AsyncSession, inst: Instrument, mid: float) -> float | None:
    base, quote, _ = _meta(inst)
    if inst.domain != "FOREX":
        return 1.0
    rate: float | None = None
    if quote != "USD" and base != "USD":
        for sym, invert in ((f"{quote}/USD", False), (f"USD/{quote}", True)):
            other = await mrepo.get_instrument(session, "FOREX", sym)
            lp = await wrepo.latest_price(session, other.id) if other else None
            if lp and lp[0] > 0:
                rate = 1.0 / lp[0] if invert else lp[0]
                break
    return ex.quote_to_usd(base, quote, mid, rate)


async def price(
    session: AsyncSession, inst: Instrument, cfg: dict[str, Any], *, fresh: bool
) -> Priced | None:
    """Latest mid. `fresh` fetches from the provider first (order placement only)."""
    if fresh:
        await ds.fetch_bars(session, inst, BAR_TF[inst.domain], limit=50, wait_s=3.0)
    lp = await wrepo.latest_price(session, inst.id)
    if lp is None:
        return None
    mid, at = lp
    usd = await _usd_rate(session, inst, mid)
    if usd is None:
        return None
    _, _, pip = _meta(inst)
    return Priced(
        inst, mid, at, ex.friction_for(inst.domain, mid, inst.asset_class_tier, pip, cfg), usd
    )


async def warm_price(session: AsyncSession, domain: str, symbol: str) -> None:
    """Fetch fresh bars before a portfolio row is locked: the fetch commits, and a commit
    would release the lock early."""
    inst = await mrepo.get_instrument(session, domain, symbol.strip().upper())
    if inst is not None:
        await ds.fetch_bars(session, inst, BAR_TF[inst.domain], limit=50, wait_s=3.0)


# ------------------------------------------------------------------ marks and summary
@dataclass
class Marked:
    order: PaperPositionOrder
    inst: Instrument | None
    mark: float | None
    unrealized: float | None
    notional_usd: float


async def mark_orders(
    session: AsyncSession, pf: PaperPortfolio, orders: list[PaperPositionOrder]
) -> list[Marked]:
    insts = await wrepo.instruments_by_id(session, list({o.instrument_id for o in orders}))
    out: list[Marked] = []
    for o in orders:
        inst = insts.get(o.instrument_id)
        mark = unreal = None
        notional = 0.0
        if o.status == "OPEN" and inst is not None and o.entry_price is not None:
            p = await price(session, inst, pf.friction_config_json or {}, fresh=False)
            if p is not None:
                mark = ex.exit_fill(_side(o.side), p.mid, p.friction)
                unreal = ex.pnl(_side(o.side), o.quantity, o.entry_price, mark) * p.usd
                notional = o.quantity * o.entry_price * p.usd
        out.append(Marked(o, inst, mark, unreal, notional))
    return out


def margin_used(marked: list[Marked]) -> float:
    return sum(
        m.notional_usd / ex.LEVERAGE.get(m.inst.domain if m.inst else "STOCK", 1.0)
        for m in marked
        if m.order.status == "OPEN"
    )


async def summarize(
    session: AsyncSession, pf: PaperPortfolio
) -> tuple[PortfolioSummary, list[Marked], list[PaperSportsBet]]:
    orders = list(await prepo.orders_for(session, pf.id, limit=500))
    marked = await mark_orders(session, pf, orders)
    bets = list(await prepo.bets_for(session, pf.id, limit=500))
    unreal = sum(m.unrealized or 0.0 for m in marked)
    pending_stakes = sum(b.stake_amount for b in bets if b.status == "PENDING")
    realized = sum(o.realized_pnl or 0.0 for o in orders) + sum(
        (b.payout or 0.0) - b.stake_amount for b in bets if b.status != "PENDING"
    )
    summary = PortfolioSummary(
        id=pf.id,
        name=pf.name,
        domain_group=pf.domain_group,
        currency=pf.currency,
        starting_capital=pf.starting_capital,
        cash=round(pf.current_cash, 2),
        equity=round(pf.current_cash + unreal + pending_stakes, 2),
        realized_pnl=round(realized, 2),
        unrealized_pnl=round(unreal, 2),
        open_positions=sum(1 for o in orders if o.status == "OPEN"),
        pending_bets=sum(1 for b in bets if b.status == "PENDING"),
        created_at=pf.created_at,
    )
    return summary, marked, bets


def order_out(m: Marked) -> OrderOut:
    o = m.order
    return OrderOut(
        id=o.id,
        domain=m.inst.domain if m.inst else "?",
        symbol=m.inst.symbol if m.inst else "?",
        display_name=m.inst.display_name if m.inst else "?",
        side=o.side,
        order_type=o.order_type,
        quantity=o.quantity,
        limit_price=o.limit_price,
        entry_price=o.entry_price,
        stop_loss=o.stop_loss,
        take_profit=o.take_profit,
        spread_cost=round(o.spread_cost, 2),
        slippage_cost=round(o.slippage_cost, 2),
        commission_cost=round(o.commission_cost, 2),
        exit_price=o.exit_price,
        realized_pnl=None if o.realized_pnl is None else round(o.realized_pnl, 2),
        mark_price=m.mark,
        unrealized_pnl=None if m.unrealized is None else round(m.unrealized, 2),
        status=o.status,
        opened_at=o.opened_at,
        closed_at=o.closed_at,
        prediction_id=o.prediction_id,
    )


def equity_curve(
    pf: PaperPortfolio,
    orders: list[PaperPositionOrder],
    bets: list[PaperSportsBet],
    equity_now: float,
    now: datetime,
) -> list[EquityPoint]:
    """Realised equity after each closed trade or settled bet, then today's marked equity."""
    events: list[tuple[datetime, float]] = []
    for o in orders:
        if o.closed_at is not None and o.realized_pnl is not None:
            events.append((o.closed_at, o.realized_pnl))
    for b in bets:
        if b.settled_at is not None:
            events.append((b.settled_at, (b.payout or 0.0) - b.stake_amount))
    events.sort(key=lambda e: e[0])
    level = pf.starting_capital
    points = [EquityPoint(time=pf.created_at, equity=round(level, 2))]
    for t, delta in events:
        level += delta
        points.append(EquityPoint(time=t, equity=round(level, 2)))
    points.append(EquityPoint(time=now, equity=round(equity_now, 2)))
    return points


# ------------------------------------------------------------------ orders
async def _instrument(session: AsyncSession, domain: str, symbol: str) -> Instrument:
    inst = await mrepo.get_instrument(session, domain, symbol.strip().upper())
    if inst is None:
        raise NotFoundError(f"Unknown {domain.lower()} symbol {symbol}")
    return inst


async def preview(
    session: AsyncSession, pf: PaperPortfolio, req: OrderRequest, *, fresh: bool = True
) -> tuple[OrderPreview, Priced | None]:
    if pf.domain_group != "TRADING":
        raise AppError(
            "This portfolio is for football bets. Create a trading portfolio for orders."
        )
    inst = await _instrument(session, req.domain, req.symbol)
    p = await price(session, inst, pf.friction_config_json or {}, fresh=fresh)
    if p is None:
        raise AppError(f"No price available for {inst.symbol} right now")
    now = datetime.now(UTC)
    problem: str | None = None
    if now - p.at > PRICE_MAX_AGE[inst.domain]:
        problem = (
            f"The latest {inst.symbol} price is from {p.at:%Y-%m-%d %H:%M} UTC, too old to trade on"
        )
    side = req.side
    fill = (
        req.limit_price
        if req.order_type == "LIMIT" and req.limit_price
        else ex.entry_fill(side, p.mid, p.friction)
    )
    problem = problem or ex.validate_levels(side, fill, req.stop_loss, req.take_profit)
    limit_marketable = (
        req.order_type == "LIMIT"
        and req.limit_price is not None
        and (req.limit_price - p.mid) * ex.sign(side) >= 0
    )
    if problem is None and limit_marketable:
        problem = (
            "A buy limit must be below the current price (a sell limit above it). "
            "Use a market order to trade now."
        )
    q = req.quantity
    spread_cost = p.friction.half_spread * q * p.usd
    slip_cost = 0.0 if req.order_type == "LIMIT" else p.friction.slippage * q * p.usd
    notional = fill * q * p.usd
    summary, marked, _ = await summarize(session, pf)
    need = notional / ex.LEVERAGE[inst.domain]
    avail = summary.equity - margin_used(marked)
    if problem is None and need > avail:
        problem = (
            f"Not enough buying power: this needs {need:,.2f} USD of margin and "
            f"{max(avail, 0):,.2f} USD is free"
        )
    return (
        OrderPreview(
            symbol=inst.symbol,
            mid=p.mid,
            price_time=p.at,
            fill_price=round(fill, 6),
            spread_cost=round(spread_cost, 2),
            slippage_cost=round(slip_cost, 2),
            commission=p.friction.commission,
            notional_usd=round(notional, 2),
            margin_required_usd=round(need, 2),
            margin_available_usd=round(max(avail, 0.0), 2),
            ok=problem is None,
            problem=problem,
        ),
        p,
    )


async def place_order(
    session: AsyncSession, pf: PaperPortfolio, req: OrderRequest, user_id: uuid.UUID
) -> OrderOut:
    """`pf` must be locked by the caller, with the price already warmed (`warm_price`)."""
    pv, p = await preview(session, pf, req, fresh=False)
    if not pv.ok or p is None:
        raise AppError(pv.problem or "Order rejected")
    if (
        req.prediction_id
        and await predrepo.get_prediction(session, req.prediction_id, user_id) is None
    ):
        raise NotFoundError("Prediction not found")
    market = req.order_type == "MARKET"
    o = PaperPositionOrder(
        portfolio_id=pf.id,
        prediction_id=req.prediction_id,
        instrument_id=p.inst.id,
        side=req.side,
        order_type=req.order_type,
        quantity=req.quantity,
        limit_price=req.limit_price,
        entry_price=pv.fill_price if market else None,
        stop_loss=req.stop_loss,
        take_profit=req.take_profit,
        spread_cost=pv.spread_cost if market else 0.0,
        slippage_cost=pv.slippage_cost if market else 0.0,
        commission_cost=pv.commission if market else 0.0,
        status="OPEN" if market else "PENDING",
    )
    session.add(o)
    if market:
        pf.current_cash -= pv.commission
    await session.flush()
    await session.refresh(o)
    out = order_out(Marked(o, p.inst, None, None, 0.0))
    await session.commit()
    return out


def _close(
    o: PaperPositionOrder,
    pf: PaperPortfolio,
    p: Priced,
    exit_price: float,
    status: str,
    at: datetime,
) -> None:
    assert o.entry_price is not None
    gross = ex.pnl(_side(o.side), o.quantity, o.entry_price, exit_price) * p.usd
    commission = p.friction.commission
    o.exit_price = round(exit_price, 6)
    o.spread_cost += p.friction.half_spread * o.quantity * p.usd
    o.slippage_cost += p.friction.slippage * o.quantity * p.usd
    o.commission_cost += commission
    o.realized_pnl = gross - o.commission_cost
    o.status = status
    o.closed_at = at
    pf.current_cash += gross - commission


async def close_order(session: AsyncSession, o: PaperPositionOrder, pf: PaperPortfolio) -> OrderOut:
    if o.status == "PENDING":
        o.status = "CANCELLED"
        o.closed_at = datetime.now(UTC)
        inst = await session.get(Instrument, o.instrument_id)
        out = order_out(Marked(o, inst, None, None, 0.0))
        await session.commit()
        return out
    if o.status != "OPEN":
        raise AppError("This position is already closed")
    inst = await session.get(Instrument, o.instrument_id)
    if inst is None:
        raise NotFoundError("Instrument not found")
    p = await price(session, inst, pf.friction_config_json or {}, fresh=False)
    if p is None:
        raise AppError(f"No price available for {inst.symbol} right now")
    _close(o, pf, p, ex.exit_fill(_side(o.side), p.mid, p.friction), "CLOSED", datetime.now(UTC))
    out = order_out(Marked(o, inst, None, None, 0.0))
    await session.commit()
    return out


# ------------------------------------------------------------------ worker: fills, exits, bets
def _bars_after(df: pd.DataFrame, after: datetime) -> pd.DataFrame:
    """Bars that opened strictly after `after`: the bar in progress when the order was
    placed is skipped, since part of its range happened before the order existed."""
    if df.empty:
        return df
    return df[pd.DatetimeIndex(df.index) > pd.Timestamp(after)]


async def process_order(
    session: AsyncSession, o: PaperPositionOrder, pf: PaperPortfolio, bars: pd.DataFrame
) -> str | None:
    """Apply limit fills and SL/TP exits from bars after the order. Returns what happened."""
    inst = await session.get(Instrument, o.instrument_id)
    if inst is None:
        return None
    p = await price(session, inst, pf.friction_config_json or {}, fresh=False)
    if p is None:
        return None
    side = _side(o.side)
    later = _bars_after(bars, o.opened_at)
    event: str | None = None
    lows: list[float] = later["low"].astype(float).tolist() if not later.empty else []
    highs: list[float] = later["high"].astype(float).tolist() if not later.empty else []
    for ts, lo_, hi_ in zip(pd.DatetimeIndex(later.index), lows, highs, strict=True):
        at = ts.to_pydatetime()
        lo, hi = float(lo_), float(hi_)
        if o.status == "PENDING":
            assert o.limit_price is not None
            if not ex.limit_hit(side, o.limit_price, lo, hi):
                continue
            o.entry_price = o.limit_price
            o.spread_cost = p.friction.half_spread * o.quantity * p.usd
            o.commission_cost = p.friction.commission
            pf.current_cash -= p.friction.commission
            o.status = "OPEN"
            event = "FILLED"
            continue  # exits are checked from the next bar on
        hit = ex.exit_trigger(side, o.stop_loss, o.take_profit, lo, hi)
        if hit:
            reason, level = hit
            _close(o, pf, p, ex.exit_fill(side, level, p.friction), f"CLOSED_{reason}", at)
            return reason
    return event


async def settle_bet(session: AsyncSession, b: PaperSportsBet, pf: PaperPortfolio) -> bool:
    fx = await session.get(SportsFixture, b.fixture_id)
    if fx is None or fx.status != "FT" or fx.home_score_ft is None or fx.away_score_ft is None:
        return False
    status, payout = bet.settle(
        b.selection, fx.home_score_ft, fx.away_score_ft, b.stake_amount, b.odds_taken
    )
    quotes, _ = await srepo.latest_odds(session, fx.id, "1X2", fx.kickoff_at)
    closing = bet.closing_fair_odds(quotes, b.selection, SHARP_BOOKMAKER)
    b.closing_sharp_odds = None if closing is None else round(closing, 4)
    b.clv_pct = bet.clv(b.odds_taken, closing)
    b.status = status
    b.payout = payout
    b.settled_at = datetime.now(UTC)
    pf.current_cash += payout
    return True


async def mark_paper(session: AsyncSession, now: datetime | None = None) -> dict[str, int]:
    now = now or datetime.now(UTC)
    out = {"filled": 0, "stopped": 0, "targets": 0, "settled": 0, "fetched": 0}
    live = await prepo.live_orders(session)
    order_ids = [o.id for o in live]
    inst_ids = sorted({o.instrument_id for o in live}, key=str)
    if inst_ids:  # one provider fetch per run, rotating through instruments with live orders
        inst = await session.get(Instrument, inst_ids[int(now.timestamp() // 900) % len(inst_ids)])
        if inst is not None:
            got = await ds.fetch_bars(session, inst, BAR_TF[inst.domain], limit=200)
            out["fetched"] = int(got.source == "twelvedata")
    bars: dict[uuid.UUID, pd.DataFrame] = {}
    for oid in order_ids:
        try:
            o = await session.get(PaperPositionOrder, oid, with_for_update=True)
            pf = (
                await session.get(PaperPortfolio, o.portfolio_id, with_for_update=True)
                if o
                else None
            )
            if o is not None and o.status not in prepo.LIVE_ORDER_STATUSES:
                await session.commit()  # closed by its owner meanwhile
                continue
            inst = await session.get(Instrument, o.instrument_id) if o else None
            if o is None or pf is None or inst is None:
                continue
            if inst.id not in bars:
                bars[inst.id] = await mrepo.load_ohlcv(
                    session, inst.id, BAR_TF[inst.domain], limit=1000
                )
            ev = await process_order(session, o, pf, bars[inst.id])
            await session.commit()
            if ev == "FILLED":
                out["filled"] += 1
            elif ev == "SL":
                out["stopped"] += 1
            elif ev == "TP":
                out["targets"] += 1
        except Exception as exc:  # one bad order must not stop the run
            log.warning("paper_order_failed", order=str(oid), error=str(exc))
            await session.rollback()
            session.expunge_all()
    for bid in [b.id for b in await prepo.pending_bets(session)]:
        try:
            b = await session.get(PaperSportsBet, bid, with_for_update=True)
            pf = (
                await session.get(PaperPortfolio, b.portfolio_id, with_for_update=True)
                if b
                else None
            )
            if b is not None and b.status != "PENDING":
                await session.commit()
                continue
            if b is None or pf is None:
                continue
            if await settle_bet(session, b, pf):
                await session.commit()
                out["settled"] += 1
        except Exception as exc:
            log.warning("paper_bet_failed", bet=str(bid), error=str(exc))
            await session.rollback()
            session.expunge_all()
    return out


# ------------------------------------------------------------------ bets
async def _bet_context(
    session: AsyncSession, pf: PaperPortfolio, prediction_id: uuid.UUID, user_id: uuid.UUID
) -> tuple[Prediction, SportsFixture, str]:
    if pf.domain_group != "SPORTS":
        raise AppError("This portfolio is for trading. Create a football portfolio for bets.")
    p = await predrepo.get_prediction(session, prediction_id, user_id)
    if p is None or p.domain != "SPORTS" or p.fixture_id is None:
        raise NotFoundError("Football forecast not found")
    if p.abstained:
        raise AppError("There is no forecast to bet on for this match")
    fx = await session.get(SportsFixture, p.fixture_id)
    if fx is None:
        raise NotFoundError("Match not found")
    if fx.kickoff_at <= datetime.now(UTC):
        raise AppError("Betting closed at kick-off")
    label = str(p.evidence_pack_json.get("asset_label", "Match"))
    return p, fx, label


async def bet_quote(
    session: AsyncSession, pf: PaperPortfolio, req: BetQuoteRequest, user_id: uuid.UUID
) -> BetQuote:
    p, fx, label = await _bet_context(session, pf, req.prediction_id, user_id)
    quotes, _ = await srepo.latest_odds(session, fx.id, "1X2", datetime.now(UTC))
    books = sorted(
        (
            BookPrice(bookmaker=q.bookmaker, odds=q.decimal_odds)
            for q in quotes
            if q.selection == req.selection
            and q.bookmaker not in SYNTHETIC_BOOKS
            and q.decimal_odds > 1
        ),
        key=lambda b: -b.odds,
    )
    if not books:
        raise AppError("No bookmaker prices for this selection yet")
    chosen = next((b for b in books if b.bookmaker == req.bookmaker), books[0])
    prob = float(p.probabilities_json.get(req.selection, 0.0))
    stake = bet.suggested_stake(prob, chosen.odds, pf.current_cash)
    return BetQuote(
        fixture=label,
        kickoff_at=fx.kickoff_at,
        selection=req.selection,
        bookmaker=chosen.bookmaker,
        odds=chosen.odds,
        model_probability=prob,
        ev_pct=round(bet.ev(prob, chosen.odds) * 100, 2),
        suggested_stake=stake,
        max_stake=round(pf.current_cash * bet.MAX_STAKE_SHARE, 2),
        bankroll=round(pf.current_cash, 2),
        books=books,
    )


async def place_bet(
    session: AsyncSession, pf: PaperPortfolio, req: BetRequest, user_id: uuid.UUID
) -> PaperSportsBet:
    q = await bet_quote(
        session,
        pf,
        BetQuoteRequest(
            prediction_id=req.prediction_id, selection=req.selection, bookmaker=req.bookmaker
        ),
        user_id,
    )
    if q.bookmaker != req.bookmaker:
        raise AppError(f"No current price from {req.bookmaker} for this selection")
    if q.ev_pct <= 0:
        raise AppError("At these odds the forecast sees no edge, so the bet is not allowed")
    if req.stake > q.max_stake + 1e-9:
        raise AppError(f"The stake is capped at 5% of the bankroll ({q.max_stake:,.2f} USD)")
    if req.stake > pf.current_cash:
        raise AppError("Not enough bankroll")
    p = await predrepo.get_prediction(session, req.prediction_id, user_id)
    assert p is not None and p.fixture_id is not None
    b = PaperSportsBet(
        portfolio_id=pf.id,
        prediction_id=p.id,
        fixture_id=p.fixture_id,
        market_type="1X2",
        selection=req.selection,
        bookmaker=q.bookmaker,
        odds_taken=q.odds,
        model_probability=q.model_probability,
        ev_pct_at_placement=q.ev_pct,
        stake_amount=round(req.stake, 2),
    )
    session.add(b)
    pf.current_cash -= b.stake_amount
    await session.flush()
    await session.refresh(b)
    await session.commit()
    return b


async def bet_out(session: AsyncSession, b: PaperSportsBet) -> BetOut:
    fx = await session.get(SportsFixture, b.fixture_id)
    label = "Match"
    if b.prediction_id:
        p = await session.get(Prediction, b.prediction_id)
        if p is not None:
            label = str(p.evidence_pack_json.get("asset_label", label))
    score = (
        f"{fx.home_score_ft}–{fx.away_score_ft}"
        if fx and fx.home_score_ft is not None and fx.away_score_ft is not None
        else None
    )
    return BetOut(
        id=b.id,
        fixture=label,
        kickoff_at=fx.kickoff_at if fx else b.placed_at,
        selection=b.selection,
        bookmaker=b.bookmaker,
        odds_taken=b.odds_taken,
        model_probability=b.model_probability,
        ev_pct_at_placement=b.ev_pct_at_placement,
        stake_amount=b.stake_amount,
        closing_sharp_odds=b.closing_sharp_odds,
        clv_pct=None if b.clv_pct is None else round(b.clv_pct, 2),
        payout=b.payout,
        status=b.status,
        placed_at=b.placed_at,
        settled_at=b.settled_at,
        score=score,
    )
