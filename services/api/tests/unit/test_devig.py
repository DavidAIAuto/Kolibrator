import math

import pytest

from app.engines.sports.devig import (
    OddsQuote,
    devig_multiplicative,
    devig_power,
    expected_value,
    implied_probabilities,
    is_value_opportunity,
    market_value_table,
    overround,
    power_exponent,
)

BOOK = [1.80, 3.70, 4.60]  # typical 1X2 with ~4.9% margin


def test_overround() -> None:
    assert math.isclose(overround(BOOK), 1 / 1.8 + 1 / 3.7 + 1 / 4.6 - 1)
    assert overround(BOOK) > 0


def test_power_devig_solves_exponent_and_sums_to_one() -> None:
    k = power_exponent(BOOK)
    assert k > 1.0
    q = implied_probabilities(BOOK)
    assert math.isclose(sum(x**k for x in q), 1.0, abs_tol=1e-10)
    p = devig_power(BOOK)
    assert math.isclose(sum(p), 1.0, abs_tol=1e-12)
    assert all(pi < qi for pi, qi in zip(p, q, strict=True))


def test_power_method_removes_more_margin_from_longshots() -> None:
    """Favourite-longshot bias: power de-vig shades longshots more than multiplicative."""
    p_pow, p_mul = devig_power(BOOK), devig_multiplicative(BOOK)
    assert p_pow[0] > p_mul[0]  # favourite gets more
    assert p_pow[2] < p_mul[2]  # longshot gets less


def test_fair_book_is_unchanged() -> None:
    fair = [2.0, 4.0, 4.0]  # Σ 1/O = 1
    assert power_exponent(fair) == 1.0
    assert devig_power(fair) == pytest.approx([0.5, 0.25, 0.25])


def test_two_way_market() -> None:
    p = devig_power([1.91, 1.91])
    assert p == pytest.approx([0.5, 0.5])


def test_invalid_odds_rejected() -> None:
    with pytest.raises(ValueError):
        implied_probabilities([1.0, 2.0])


def test_expected_value() -> None:
    assert math.isclose(expected_value(0.55, 2.0), 0.10)
    assert expected_value(0.30, 3.0) < 0


@pytest.mark.parametrize(
    ("ev", "q", "p", "ok"),
    [
        (0.05, 0.80, 0.40, True),
        (0.039, 0.80, 0.40, False),  # EV just below +4%
        (0.10, 0.74, 0.40, False),  # data quality below 0.75
        (0.30, 0.90, 0.14, False),  # longshot tail
        (0.04, 0.75, 0.15, True),  # boundaries inclusive
    ],
)
def test_value_flag_rule(ev: float, q: float, p: float, ok: bool) -> None:
    assert is_value_opportunity(ev, q, p) is ok


def test_market_value_table_uses_best_odds_and_sharp_reference() -> None:
    quotes = [
        OddsQuote("pinnacle", "HOME", 2.10),
        OddsQuote("pinnacle", "DRAW", 3.50),
        OddsQuote("pinnacle", "AWAY", 3.80),
        OddsQuote("softbook", "HOME", 2.25),
        OddsQuote("softbook", "DRAW", 3.30),
        OddsQuote("softbook", "AWAY", 3.40),
    ]
    model = {"HOME": 0.50, "DRAW": 0.27, "AWAY": 0.23}
    rows, fair, books = market_value_table(
        model, quotes, data_quality=0.9, reference_bookmaker="pinnacle"
    )
    home = next(r for r in rows if r.selection == "HOME")
    assert home.best_odds == 2.25 and home.best_bookmaker == "softbook"
    assert math.isclose(home.ev or 0, 0.5 * 2.25 - 1)
    assert home.is_value  # +12.5% EV, Q 0.9, p 0.5
    assert fair is not None and math.isclose(sum(fair.values()), 1.0)
    assert fair == pytest.approx(
        dict(zip(["HOME", "DRAW", "AWAY"], devig_power([2.10, 3.50, 3.80]), strict=True))
    )
    assert set(books) == {"pinnacle", "softbook"}


def test_value_table_without_odds_has_no_ev() -> None:
    rows, fair, _ = market_value_table({"YES": 0.6, "NO": 0.4}, [], 0.9)
    assert fair is None and all(r.ev is None and not r.is_value for r in rows)
