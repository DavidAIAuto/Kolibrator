"""Simulated FX / stock execution (Phase 5). Pure functions only; internal ledgers, no
real orders are ever sent anywhere (spec §1.5).

Prices: stored bars are mid prices. A market buy fills at mid + half the spread + slippage,
a sell at mid − half − slippage; closing a position crosses the spread again. Limit orders
fill at their limit once a later bar trades through it. Stop-loss and take-profit are
checked against later bars' high/low; when one bar touches both, the stop-loss is assumed
to have hit first (the conservative reading of an ambiguous bar).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.engines.forex.engine import TIER_SPREAD_PIPS

Side = Literal["BUY", "SELL"]
DEFAULT_STOCK_SPREAD_BPS = 2.0
DEFAULT_SLIPPAGE_BPS = 0.5
LEVERAGE = {"FOREX": 30.0, "STOCK": 1.0}  # retail-style caps on open notional / equity


@dataclass(frozen=True)
class Friction:
    half_spread: float  # absolute price distance, mid → fill
    slippage: float  # absolute price distance
    commission: float  # flat, per fill


def friction_for(
    domain: str, mid: float, tier: str | None, pip_size: float, cfg: Mapping[str, Any]
) -> Friction:
    slip_bps = float(cfg.get("slippage_bps", DEFAULT_SLIPPAGE_BPS))
    if domain == "FOREX":
        pips = float(
            cfg.get(
                f"fx_spread_pips_{(tier or 'MAJOR').lower()}",
                TIER_SPREAD_PIPS.get(tier or "MAJOR", 3.0),
            )
        )
        half = pips * pip_size / 2.0
    else:
        half = mid * float(cfg.get("stock_spread_bps", DEFAULT_STOCK_SPREAD_BPS)) / 1e4 / 2.0
    return Friction(half, mid * slip_bps / 1e4, float(cfg.get("commission_flat", 0.0)))


def sign(side: Side) -> int:
    return 1 if side == "BUY" else -1


def entry_fill(side: Side, mid: float, f: Friction) -> float:
    return mid + sign(side) * (f.half_spread + f.slippage)


def exit_fill(side: Side, mid: float, f: Friction) -> float:
    """Closing a long sells (below mid); closing a short buys (above mid)."""
    return mid - sign(side) * (f.half_spread + f.slippage)


def pnl(side: Side, qty: float, entry: float, exit_: float) -> float:
    return (exit_ - entry) * qty * sign(side)


def validate_levels(
    side: Side, ref: float, stop_loss: float | None, take_profit: float | None
) -> str | None:
    """An error message when SL/TP sit on the wrong side of the reference price."""
    if stop_loss is not None and (stop_loss - ref) * sign(side) >= 0:
        return f"The stop-loss must be {'below' if side == 'BUY' else 'above'} the entry price"
    if take_profit is not None and (take_profit - ref) * sign(side) <= 0:
        return f"The take-profit must be {'above' if side == 'BUY' else 'below'} the entry price"
    return None


def limit_hit(side: Side, limit: float, low: float, high: float) -> bool:
    """A buy limit fills when price trades down to it; a sell limit when it trades up."""
    return low <= limit if side == "BUY" else high >= limit


ExitReason = Literal["SL", "TP"]


def exit_trigger(
    side: Side, stop_loss: float | None, take_profit: float | None, low: float, high: float
) -> tuple[ExitReason, float] | None:
    """(reason, level) if this bar touched the stop or the target. Stop first if both."""
    sl_hit = stop_loss is not None and (low <= stop_loss if side == "BUY" else high >= stop_loss)
    tp_hit = take_profit is not None and (
        high >= take_profit if side == "BUY" else low <= take_profit
    )
    if sl_hit:
        assert stop_loss is not None
        return "SL", stop_loss
    if tp_hit:
        assert take_profit is not None
        return "TP", take_profit
    return None


def quote_to_usd(base: str, quote: str, price: float, quote_usd_rate: float | None) -> float | None:
    """Multiplier turning an amount in the pair's quote currency into USD.
    `quote_usd_rate` is USD per one unit of the quote currency, when known."""
    if quote == "USD":
        return 1.0
    if base == "USD":
        return 1.0 / price if price > 0 else None
    return quote_usd_rate
