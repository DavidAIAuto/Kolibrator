"""Bookmaker margin removal and expected value (§7.4).

q_i = 1/O_i,  overround V = Σq_i − 1
Power method: find k with Σ q_i^k = 1, fair p_i = q_i^k   (k > 1 when V > 0)
EV_i = p_model_i · O_best_i − 1
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from scipy.optimize import brentq

EV_THRESHOLD = 0.04
MIN_QUALITY_FOR_VALUE = 0.75
MIN_MODEL_PROB_FOR_VALUE = 0.15


def implied_probabilities(odds: Sequence[float]) -> list[float]:
    if any(o <= 1.0 for o in odds):
        raise ValueError("decimal odds must be > 1.0")
    return [1.0 / o for o in odds]


def overround(odds: Sequence[float]) -> float:
    return sum(implied_probabilities(odds)) - 1.0


def devig_multiplicative(odds: Sequence[float]) -> list[float]:
    q = implied_probabilities(odds)
    s = sum(q)
    return [x / s for x in q]


def power_exponent(odds: Sequence[float]) -> float:
    q = implied_probabilities(odds)
    if abs(sum(q) - 1.0) < 1e-12:
        return 1.0
    k: float = brentq(lambda k: sum(x**k for x in q) - 1.0, 1e-6, 100.0, xtol=1e-12)
    return k


def devig_power(odds: Sequence[float]) -> list[float]:
    q = implied_probabilities(odds)
    k = power_exponent(odds)
    p = [x**k for x in q]
    s = sum(p)  # ≈1 already; renormalise away solver tolerance
    return [x / s for x in p]


def expected_value(p_model: float, decimal_odds: float) -> float:
    return p_model * decimal_odds - 1.0


def is_value_opportunity(ev: float, data_quality: float, p_model: float) -> bool:
    return (
        ev >= EV_THRESHOLD
        and data_quality >= MIN_QUALITY_FOR_VALUE
        and p_model >= MIN_MODEL_PROB_FOR_VALUE
    )


@dataclass(frozen=True)
class OddsQuote:
    bookmaker: str
    selection: str
    decimal_odds: float


@dataclass(frozen=True)
class SelectionValue:
    selection: str
    model_probability: float
    market_fair_probability: float | None
    best_odds: float | None
    best_bookmaker: str | None
    ev: float | None
    is_value: bool


def market_value_table(
    model_probs: Mapping[str, float],
    quotes: Sequence[OddsQuote],
    data_quality: float,
    reference_bookmaker: str | None = None,
) -> tuple[list[SelectionValue], dict[str, float] | None, dict[str, float]]:
    """Per-selection EV vs best available odds.

    Fair market probabilities come from power-devigging one complete book: the
    `reference_bookmaker` if it quotes every selection (e.g. a sharp book), else the
    complete book with the lowest overround. Returns (rows, fair_probs, overrounds).
    """
    sels = list(model_probs)
    books: dict[str, dict[str, float]] = {}
    for q in quotes:
        if q.selection in model_probs:
            books.setdefault(q.bookmaker, {})[q.selection] = q.decimal_odds
    complete = {b: o for b, o in books.items() if all(s in o for s in sels)}
    overrounds = {b: overround([o[s] for s in sels]) for b, o in complete.items()}
    fair: dict[str, float] | None = None
    if complete:
        ref = (
            reference_bookmaker
            if reference_bookmaker in complete
            else min(overrounds, key=lambda b: overrounds[b])
        )
        fair = dict(zip(sels, devig_power([complete[ref][s] for s in sels]), strict=True))

    rows: list[SelectionValue] = []
    for s in sels:
        offers = [(o[s], b) for b, o in books.items() if s in o]
        best, book = max(offers) if offers else (None, None)
        ev = expected_value(model_probs[s], best) if best else None
        rows.append(
            SelectionValue(
                selection=s,
                model_probability=model_probs[s],
                market_fair_probability=fair[s] if fair else None,
                best_odds=best,
                best_bookmaker=book,
                ev=ev,
                is_value=ev is not None and is_value_opportunity(ev, data_quality, model_probs[s]),
            )
        )
    return rows, fair, overrounds
