import math

import numpy as np
import pytest

from app.engines.sports import dixon_coles as dc


def _simulate(seed: int = 7, seasons: int = 2) -> tuple[list[dc.DCMatch], dict[str, float]]:
    """Synthetic double round-robin league from known parameters (test-only data)."""
    rng = np.random.default_rng(seed)
    teams = [f"T{i:02d}" for i in range(12)]
    attack = dict(zip(teams, np.linspace(-0.45, 0.45, len(teams)), strict=True))
    defence = dict(zip(teams, np.linspace(0.3, -0.3, len(teams)), strict=True))
    gamma = 0.28
    matches: list[dc.DCMatch] = []
    day = 0
    for _ in range(seasons):
        for h in teams:
            for a in teams:
                if h == a:
                    continue
                lh = math.exp(attack[h] + defence[a] + gamma)
                la = math.exp(attack[a] + defence[h])
                matches.append(dc.DCMatch(h, a, int(rng.poisson(lh)), int(rng.poisson(la)), day))
                day += 1
    return matches, {"gamma": gamma, **{f"att_{t}": float(v) for t, v in attack.items()}}


TRUE_GAMMA = 0.28


@pytest.fixture(scope="module")
def fitted() -> tuple[dc.DCParams, dict[str, float], list[dc.DCMatch]]:
    matches, truth = _simulate(seasons=30)  # ~4k matches → tight sampling error
    return dc.fit_dixon_coles(matches, xi=0.0), truth, matches


Fitted = tuple[dc.DCParams, dict[str, float], list[dc.DCMatch]]


def test_fit_is_a_maximum_likelihood_estimate(fitted: Fitted) -> None:
    """MLE property: the fitted NLL is no worse than the NLL at the generating params."""
    p, truth, matches = fitted
    assert p.converged
    true_att = {t: truth[f"att_{t}"] for t in p.teams}
    true_def = dict(zip(p.teams, np.linspace(0.3, -0.3, len(p.teams)), strict=True))
    nll_truth = dc.negative_log_likelihood(matches, true_att, true_def, TRUE_GAMMA, 0.0)
    nll_fit = dc.negative_log_likelihood(matches, p.attack, p.defence, p.home_adv, p.rho)
    assert nll_fit <= nll_truth
    assert math.isclose(nll_fit, p.neg_log_likelihood, rel_tol=1e-9)


def test_fit_recovers_parameters(fitted: Fitted) -> None:
    p, truth, _ = fitted
    assert abs(sum(p.attack.values())) < 1e-6  # identifiability constraint Σα = 0
    assert abs(p.home_adv - TRUE_GAMMA) < 0.1
    est = np.array([p.attack[t] for t in p.teams])
    true = np.array([truth[f"att_{t}"] for t in p.teams])
    assert np.corrcoef(est, true)[0, 1] > 0.95
    assert dc.RHO_BOUNDS[0] <= p.rho <= dc.RHO_BOUNDS[1]


def test_time_decay_downweights_old_matches() -> None:
    matches, _ = _simulate(seasons=1)
    recent = dc.fit_dixon_coles(matches, xi=0.0025)
    flat = dc.fit_dixon_coles(matches, xi=0.0)
    assert recent.neg_log_likelihood < flat.neg_log_likelihood  # weights < 1 shrink NLL


def test_unknown_team_raises(fitted: Fitted) -> None:
    with pytest.raises(KeyError):
        fitted[0].lambdas("T00", "PROMOTED_FC")


def test_tau_is_identity_when_rho_zero() -> None:
    g = np.arange(3)
    H, A = np.meshgrid(g, g, indexing="ij")
    lam = np.full(H.shape, 1.4)
    assert np.allclose(dc.tau(H, A, lam, lam, 0.0), 1.0)


def test_score_matrix_normalised_and_shape() -> None:
    M = dc.score_matrix(1.6, 1.1, -0.08)
    assert M.shape == (9, 9)
    assert math.isclose(M.sum(), 1.0, abs_tol=1e-12)
    assert (M >= 0).all()


def test_rho_shifts_low_score_mass() -> None:
    base = dc.score_matrix(1.3, 1.1, 0.0)
    neg = dc.score_matrix(1.3, 1.1, -0.1)
    # ρ < 0 inflates 0-0 and 1-1 relative to independent Poisson
    assert neg[0, 0] > base[0, 0] and neg[1, 1] > base[1, 1]
    assert neg[1, 0] < base[1, 0]


def test_markets_are_coherent() -> None:
    M = dc.score_matrix(1.7, 1.05, -0.06)
    x12 = dc.one_x_two(M)
    assert math.isclose(sum(x12.values()), 1.0, abs_tol=1e-12)
    assert x12["HOME"] > x12["AWAY"]
    # Derivations from the spec
    h, a = np.indices(M.shape)
    assert math.isclose(x12["HOME"], M[h > a].sum())
    assert math.isclose(dc.over_under(M, 2.5)["OVER"], M[h + a >= 3].sum())
    assert math.isclose(dc.btts(M)["YES"], M[(h >= 1) & (a >= 1)].sum())
    # Monotone over lines
    assert (
        dc.over_under(M, 1.5)["OVER"]
        > dc.over_under(M, 2.5)["OVER"]
        > dc.over_under(M, 3.5)["OVER"]
    )
    dch = dc.double_chance(M)
    assert math.isclose(dch["HOME_OR_DRAW"], x12["HOME"] + x12["DRAW"])
    with pytest.raises(ValueError):
        dc.over_under(M, 2.0)


def test_asian_handicap_settlement() -> None:
    M = dc.score_matrix(1.5, 1.2, -0.05)
    x12 = dc.one_x_two(M)
    half = dc.asian_handicap(M, -0.5)
    assert math.isclose(half["WIN"], x12["HOME"]) and half["PUSH"] == 0
    level = dc.asian_handicap(M, 0.0)
    assert math.isclose(level["PUSH"], x12["DRAW"])
    q = dc.asian_handicap(M, -0.25)  # draw → half loss
    assert math.isclose(q["HALF_LOSS"], x12["DRAW"]) and math.isclose(q["WIN"], x12["HOME"])
    q75 = dc.asian_handicap(M, -0.75)  # win by exactly 1 → half win
    one_goal = sum(M[i + 1, i] for i in range(8))
    assert math.isclose(q75["HALF_WIN"], one_goal)
    for line in (-1.5, -1.0, -0.75, -0.25, 0.0, 0.5):
        assert math.isclose(sum(dc.asian_handicap(M, line).values()), 1.0, abs_tol=1e-12)
    # Push-adjusted fair probability on level ball equals P(H | not draw)
    fair = dc.ah_fair_win_probability(level)
    assert math.isclose(fair, x12["HOME"] / (1 - x12["DRAW"]))


def test_correct_score_and_team_totals() -> None:
    M = dc.score_matrix(1.4, 1.0, -0.05)
    top = dc.correct_score_top(M, 5)
    assert len(top) == 5
    probs = [t["probability"] for t in top]
    assert probs == sorted(probs, reverse=True)
    tt = dc.team_totals(M)
    assert math.isclose(tt["HOME_OU_0.5"]["UNDER"], M[0, :].sum())


def test_all_markets_first_half_scaled() -> None:
    m = dc.all_markets(1.5, 1.2, -0.05)
    assert m["1H_1X2"]["DRAW"] > m["1X2"]["DRAW"]  # lower scoring → more draws
    assert set(m) >= {
        "1X2",
        "DOUBLE_CHANCE",
        "OU_1_5",
        "OU_2_5",
        "OU_3_5",
        "BTTS",
        "ASIAN_HANDICAP",
        "CORRECT_SCORE_TOP5",
        "TEAM_TOTALS",
    }
