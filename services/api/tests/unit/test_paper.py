from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pandas as pd
import pytest

from app.engines.sports.devig import OddsQuote
from app.paper_trading import betting as bet
from app.paper_trading import execution as ex
from app.paper_trading.service import _bars_after, equity_curve

FX = ex.friction_for("FOREX", 1.1000, "MAJOR", 0.0001, {"slippage_bps": 0.5})


# ------------------------------------------------------------------ fills and costs
def test_fx_major_friction_defaults() -> None:
    assert FX.half_spread == pytest.approx(0.00005)  # 1 pip spread → half a pip each side
    assert FX.slippage == pytest.approx(1.1 * 0.5 / 1e4)
    assert FX.commission == 0.0


def test_friction_config_overrides() -> None:
    f = ex.friction_for(
        "FOREX", 1.1, "MINOR", 0.0001, {"fx_spread_pips_minor": 4, "commission_flat": 2}
    )
    assert f.half_spread == pytest.approx(0.0002) and f.commission == 2.0
    s = ex.friction_for("STOCK", 200.0, None, 0.01, {"stock_spread_bps": 10, "slippage_bps": 0})
    assert s.half_spread == pytest.approx(200 * 10 / 1e4 / 2) and s.slippage == 0.0


def test_buy_pays_above_mid_sell_receives_below() -> None:
    buy, sell = ex.entry_fill("BUY", 1.1, FX), ex.entry_fill("SELL", 1.1, FX)
    assert buy > 1.1 > sell
    assert buy - 1.1 == pytest.approx(1.1 - sell)
    # Closing crosses the spread again: an instant round trip always loses the costs.
    assert ex.pnl("BUY", 1000, buy, ex.exit_fill("BUY", 1.1, FX)) < 0
    assert ex.pnl("SELL", 1000, sell, ex.exit_fill("SELL", 1.1, FX)) < 0


@pytest.mark.parametrize(
    ("side", "entry", "exit_", "expected"),
    [
        ("BUY", 1.10, 1.12, 20.0),
        ("BUY", 1.10, 1.09, -10.0),
        ("SELL", 1.10, 1.08, 20.0),
        ("SELL", 1.10, 1.11, -10.0),
    ],
)
def test_long_and_short_pnl(side: ex.Side, entry: float, exit_: float, expected: float) -> None:
    assert ex.pnl(side, 1000, entry, exit_) == pytest.approx(expected)


def test_level_validation() -> None:
    assert ex.validate_levels("BUY", 1.1, 1.09, 1.12) is None
    assert ex.validate_levels("SELL", 1.1, 1.11, 1.08) is None
    assert "below" in (ex.validate_levels("BUY", 1.1, 1.11, None) or "")
    assert "above" in (ex.validate_levels("BUY", 1.1, None, 1.09) or "")
    assert "above" in (ex.validate_levels("SELL", 1.1, 1.09, None) or "")


def test_limit_fills_only_when_traded_through() -> None:
    assert ex.limit_hit("BUY", 1.095, low=1.094, high=1.10)
    assert not ex.limit_hit("BUY", 1.095, low=1.096, high=1.10)
    assert ex.limit_hit("SELL", 1.105, low=1.10, high=1.106)
    assert not ex.limit_hit("SELL", 1.105, low=1.10, high=1.104)


def test_stop_loss_wins_when_one_bar_touches_both() -> None:
    assert ex.exit_trigger("BUY", 1.09, 1.12, low=1.085, high=1.125) == ("SL", 1.09)
    assert ex.exit_trigger("SELL", 1.11, 1.08, low=1.075, high=1.115) == ("SL", 1.11)
    assert ex.exit_trigger("BUY", 1.09, 1.12, low=1.095, high=1.121) == ("TP", 1.12)
    assert ex.exit_trigger("BUY", 1.09, 1.12, low=1.095, high=1.11) is None
    assert ex.exit_trigger("BUY", None, None, low=0.5, high=2.0) is None


def test_quote_currency_conversion() -> None:
    assert ex.quote_to_usd("EUR", "USD", 1.1, None) == 1.0
    assert ex.quote_to_usd("USD", "JPY", 150.0, None) == pytest.approx(1 / 150)
    assert ex.quote_to_usd("EUR", "GBP", 0.85, 1.27) == 1.27
    assert ex.quote_to_usd("EUR", "GBP", 0.85, None) is None  # unknown cross rate: refuse


def test_bars_before_or_at_order_time_are_ignored() -> None:
    idx = pd.date_range("2026-01-05 10:00", periods=4, freq="1h", tz="UTC")
    df = pd.DataFrame({"low": [1, 2, 3, 4], "high": [1, 2, 3, 4]}, index=idx)
    placed = datetime(2026, 1, 5, 11, 30, tzinfo=UTC)  # inside the 11:00 bar
    assert list(_bars_after(df, placed)["low"]) == [3, 4]


# ------------------------------------------------------------------ betting
def test_kelly_and_quarter_kelly_cap() -> None:
    assert bet.kelly(0.5, 2.0) == 0.0  # fair price: no edge
    assert bet.kelly(0.55, 2.0) == pytest.approx(0.10)
    assert bet.suggested_stake(0.55, 2.0, 10_000) == pytest.approx(250.0)  # 0.25 × 10%
    assert bet.suggested_stake(0.9, 3.0, 10_000) == pytest.approx(500.0)  # capped at 5%


def test_no_stake_without_edge() -> None:
    assert bet.suggested_stake(0.4, 2.4, 10_000) == 0.0
    assert bet.suggested_stake(0.6, 2.0, 0) == 0.0
    assert bet.ev(0.4, 2.4) < 0


@pytest.mark.parametrize(
    ("sel", "h", "a", "status", "payout"),
    [("HOME", 2, 1, "WON", 250.0), ("DRAW", 1, 1, "WON", 250.0), ("AWAY", 2, 1, "LOST", 0.0)],
)
def test_settlement(sel: str, h: int, a: int, status: str, payout: float) -> None:
    assert bet.settle(sel, h, a, 100.0, 2.5) == (status, payout)


def test_clv_sign_against_devigged_close() -> None:
    closing = [
        OddsQuote("pinnacle", "HOME", 2.0),
        OddsQuote("pinnacle", "DRAW", 3.6),
        OddsQuote("pinnacle", "AWAY", 4.2),
    ]
    fair = bet.closing_fair_odds(closing, "HOME", "pinnacle")
    assert fair is not None and fair > 2.0  # removing the margin lengthens the price
    assert bet.clv(fair * 1.05, fair) == pytest.approx(5.0)
    assert (bet.clv(fair * 0.9, fair) or 0) < 0
    assert bet.clv(2.0, None) is None
    assert bet.closing_fair_odds([], "HOME", "pinnacle") is None


# ------------------------------------------------------------------ equity curve
def test_equity_curve_realised_steps_then_mark() -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    pf: Any = SimpleNamespace(starting_capital=10_000.0, created_at=t0)
    orders: Any = [
        SimpleNamespace(closed_at=t0 + timedelta(days=2), realized_pnl=-50.0),
        SimpleNamespace(closed_at=t0 + timedelta(days=1), realized_pnl=120.0),
        SimpleNamespace(closed_at=None, realized_pnl=None),
    ]
    bets: Any = [SimpleNamespace(settled_at=t0 + timedelta(days=3), payout=0.0, stake_amount=30.0)]
    pts = equity_curve(pf, orders, bets, 10_100.0, t0 + timedelta(days=4))
    assert [p.equity for p in pts] == [10_000.0, 10_120.0, 10_070.0, 10_040.0, 10_100.0]
