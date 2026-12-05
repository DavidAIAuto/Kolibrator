"""Simulated football bets (Phase 5). Pure functions; internal ledger only (spec §1.5).

Stakes follow quarter-Kelly: a quarter of the Kelly fraction (p·o − 1)/(o − 1) of the
bankroll, capped at 5%. Full Kelly is only optimal if the probabilities are exactly right;
a quarter of it keeps most of the growth with far less risk from model error. Only
positive-expected-value selections can be bet.

Closing-line value (CLV) compares the odds taken with the sharp bookmaker's de-vigged
closing price: beating the close over many bets is the most reliable sign of real edge,
long before profit and loss are statistically meaningful.
"""

from collections.abc import Sequence

from app.engines.sports.devig import OddsQuote, fair_probabilities
from app.evaluation.metrics import clv_pct

KELLY_FRACTION = 0.25
MAX_STAKE_SHARE = 0.05
SELECTIONS_1X2 = ("HOME", "DRAW", "AWAY")


def ev(p: float, odds: float) -> float:
    """Expected profit per unit staked."""
    return p * odds - 1.0


def kelly(p: float, odds: float) -> float:
    if odds <= 1.0:
        return 0.0
    return max(0.0, (p * odds - 1.0) / (odds - 1.0))


def suggested_stake(
    p: float,
    odds: float,
    bankroll: float,
    fraction: float = KELLY_FRACTION,
    cap: float = MAX_STAKE_SHARE,
) -> float:
    if bankroll <= 0 or ev(p, odds) <= 0:
        return 0.0
    return round(min(fraction * kelly(p, odds), cap) * bankroll, 2)


def result_1x2(home_goals: int, away_goals: int) -> str:
    return "HOME" if home_goals > away_goals else "AWAY" if home_goals < away_goals else "DRAW"


def settle(
    selection: str, home_goals: int, away_goals: int, stake: float, odds: float
) -> tuple[str, float]:
    """(status, payout). The payout includes the returned stake."""
    if result_1x2(home_goals, away_goals) == selection:
        return "WON", round(stake * odds, 2)
    return "LOST", 0.0


def closing_fair_odds(
    closing: Sequence[OddsQuote], selection: str, sharp_book: str
) -> float | None:
    """Fair (vig-free) closing odds for `selection`, preferring the sharp book."""
    fair, _, _ = fair_probabilities(closing, list(SELECTIONS_1X2), sharp_book)
    if not fair or fair.get(selection, 0) <= 0:
        return None
    return 1.0 / fair[selection]


def clv(odds_taken: float, closing_fair: float | None) -> float | None:
    if closing_fair is None or closing_fair <= 1.0 or odds_taken <= 1.0:
        return None
    return clv_pct(odds_taken, closing_fair)
