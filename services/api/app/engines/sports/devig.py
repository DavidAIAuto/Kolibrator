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


# Aggregate columns (best price per selection across books) are not a coherent book: their
# overround is near zero or negative, so they must never be devigged as a reference.
SYNTHETIC_BOOKS = frozenset({"market_max"})
CONSENSUS_BOOK = "market_avg"


def _books(quotes: Sequence[OddsQuote], sels: Sequence[str]) -> dict[str, dict[str, float]]:
    books: dict[str, dict[str, float]] = {}
    for q in quotes:
        if q.selection in sels and q.decimal_odds > 1.0:
            books.setdefault(q.bookmaker, {})[q.selection] = q.decimal_odds
    return books


def fair_probabilities(
    quotes: Sequence[OddsQuote], sels: Sequence[str], reference_bookmaker: str | None = None
) -> tuple[dict[str, float] | None, str | None, dict[str, float]]:
    """Power-devigged probabilities from one complete, real book.

    Preference: `reference_bookmaker` (a sharp book), then the market-average consensus,
    then the complete real book with the lowest overround. Returns (fair, book, overrounds).
    """
    complete = {
        b: o
        for b, o in _books(quotes, sels).items()
        if b not in SYNTHETIC_BOOKS and all(s in o for s in sels)
    }
    overrounds = {b: overround([o[s] for s in sels]) for b, o in complete.items()}
    if not complete:
        return None, None, overrounds
    for pref in (reference_bookmaker, CONSENSUS_BOOK):
        if pref in complete:
            ref = pref
            break
    else:
        ref = min(overrounds, key=lambda b: overrounds[b])
    fair = dict(zip(sels, devig_power([complete[ref][s] for s in sels]), strict=True))
    return fair, ref, overrounds


def market_value_table(
    model_probs: Mapping[str, float],
    quotes: Sequence[OddsQuote],
    data_quality: float,
    reference_bookmaker: str | None = None,
) -> tuple[list[SelectionValue], dict[str, float] | None, dict[str, float]]:
    """Per-selection EV vs the best available odds (any book, incl. best-price aggregates);
    fair market probabilities from `fair_probabilities`. Returns (rows, fair, overrounds)."""
    sels = list(model_probs)
    books = _books(quotes, sels)
    fair, _, overrounds = fair_probabilities(quotes, sels, reference_bookmaker)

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
