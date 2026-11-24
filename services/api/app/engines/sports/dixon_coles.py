"""Time-decayed Dixon-Coles bivariate Poisson (§7.4) and the coherent score matrix.

    λ_home = exp(α_H + β_A + γ)      λ_away = exp(α_A + β_H)
α = attack strength, β = defensive weakness (higher → concedes more), γ = home advantage,
ρ = low-score dependence. Identifiability: Σα = 0. Weights φ(t) = exp(−ξ·days_ago).
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize
from scipy.special import gammaln

MAX_GOALS = 8  # matrix covers 0..8 → 9×9
DEFAULT_XI = 0.0025
FIRST_HALF_SHARE = 0.44
RHO_BOUNDS = (-0.25, 0.25)


@dataclass(frozen=True)
class DCMatch:
    home: str
    away: str
    home_goals: int
    away_goals: int
    days_ago: float


@dataclass
class DCParams:
    teams: list[str]
    attack: dict[str, float]
    defence: dict[str, float]
    home_adv: float
    rho: float
    xi: float
    n_matches: int
    converged: bool
    neg_log_likelihood: float
    fitted_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    first_half_share: float = FIRST_HALF_SHARE

    def has_team(self, team: str) -> bool:
        return team in self.attack

    def lambdas(self, home: str, away: str) -> tuple[float, float]:
        if not (self.has_team(home) and self.has_team(away)):
            missing = [t for t in (home, away) if not self.has_team(t)]
            raise KeyError(f"no rating history for {missing}")
        lh = math.exp(self.attack[home] + self.defence[away] + self.home_adv)
        la = math.exp(self.attack[away] + self.defence[home])
        return lh, la


def tau(
    h: NDArray[np.int64],
    a: NDArray[np.int64],
    lh: NDArray[np.float64],
    la: NDArray[np.float64],
    rho: float,
) -> NDArray[np.float64]:
    """Dixon-Coles low-score correction factor (vectorised)."""
    out = np.ones_like(lh, dtype=float)
    m00 = (h == 0) & (a == 0)
    m01 = (h == 0) & (a == 1)
    m10 = (h == 1) & (a == 0)
    m11 = (h == 1) & (a == 1)
    out[m00] = 1.0 - lh[m00] * la[m00] * rho
    out[m01] = 1.0 + lh[m01] * rho
    out[m10] = 1.0 + la[m10] * rho
    out[m11] = 1.0 - rho
    return out


def _poisson_logpmf(k: NDArray[np.int64], lam: NDArray[np.float64]) -> NDArray[np.float64]:
    out: NDArray[np.float64] = k * np.log(lam) - lam - gammaln(k + 1)
    return out


def negative_log_likelihood(
    matches: Sequence[DCMatch],
    attack: dict[str, float],
    defence: dict[str, float],
    home_adv: float,
    rho: float,
    xi: float = 0.0,
) -> float:
    """Weighted DC negative log-likelihood of `matches` under given parameters."""
    used = [m for m in matches if m.home in attack and m.away in attack]
    hg = np.array([m.home_goals for m in used])
    ag = np.array([m.away_goals for m in used])
    lh = np.exp([attack[m.home] + defence[m.away] + home_adv for m in used])
    la = np.exp([attack[m.away] + defence[m.home] for m in used])
    w = np.exp(-xi * np.array([m.days_ago for m in used], dtype=float))
    t = np.clip(tau(hg, ag, lh, la, rho), 1e-10, None)
    ll = np.log(t) + _poisson_logpmf(hg, lh) + _poisson_logpmf(ag, la)
    return float(-(w * ll).sum())


def fit_dixon_coles(
    matches: Sequence[DCMatch], xi: float = DEFAULT_XI, min_matches_per_team: int = 6
) -> DCParams:
    counts: dict[str, int] = {}
    for m in matches:
        counts[m.home] = counts.get(m.home, 0) + 1
        counts[m.away] = counts.get(m.away, 0) + 1
    teams = sorted(t for t, c in counts.items() if c >= min_matches_per_team)
    if len(teams) < 4:
        raise ValueError("need ≥ 4 teams with sufficient history to fit Dixon-Coles")
    tidx = {t: i for i, t in enumerate(teams)}
    used = [m for m in matches if m.home in tidx and m.away in tidx]
    hi = np.array([tidx[m.home] for m in used])
    ai = np.array([tidx[m.away] for m in used])
    hg = np.array([m.home_goals for m in used])
    ag = np.array([m.away_goals for m in used])
    w = np.exp(-xi * np.array([m.days_ago for m in used], dtype=float))
    n = len(teams)

    def unpack(theta: NDArray[np.float64]) -> tuple[NDArray[np.float64], ...]:
        att = np.append(theta[: n - 1], -theta[: n - 1].sum())
        dfn = theta[n - 1 : 2 * n - 1]
        return att, dfn, theta[2 * n - 1 : 2 * n], theta[2 * n : 2 * n + 1]

    def nll(theta: NDArray[np.float64]) -> float:
        att, dfn, gam, rho = unpack(theta)
        lh = np.exp(att[hi] + dfn[ai] + gam[0])
        la = np.exp(att[ai] + dfn[hi])
        t = np.clip(tau(hg, ag, lh, la, float(rho[0])), 1e-10, None)
        ll = np.log(t) + _poisson_logpmf(hg, lh) + _poisson_logpmf(ag, la)
        return float(-(w * ll).sum())

    x0 = np.concatenate([np.zeros(n - 1), np.zeros(n), [0.25], [-0.05]])
    bounds = [(-3.0, 3.0)] * (2 * n - 1) + [(-1.0, 1.0), RHO_BOUNDS]
    res = minimize(nll, x0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 2000})
    att, dfn, gam, rho = unpack(res.x)
    return DCParams(
        teams=teams,
        attack={t: float(att[i]) for t, i in tidx.items()},
        defence={t: float(dfn[i]) for t, i in tidx.items()},
        home_adv=float(gam[0]),
        rho=float(rho[0]),
        xi=xi,
        n_matches=len(used),
        converged=bool(res.success),
        neg_log_likelihood=float(res.fun),
    )


# --------------------------------------------------------------------------- matrix
def score_matrix(
    lh: float, la: float, rho: float, max_goals: int = MAX_GOALS
) -> NDArray[np.float64]:
    """M[h, a] = τ·Pois(h; λh)·Pois(a; λa) for h, a ∈ 0..max_goals, normalised to Σ=1."""
    if lh <= 0 or la <= 0:
        raise ValueError("goal rates must be positive")
    g = np.arange(max_goals + 1)
    H, A = np.meshgrid(g, g, indexing="ij")
    LH = np.full(H.shape, lh)
    LA = np.full(A.shape, la)
    M = np.exp(_poisson_logpmf(H, LH) + _poisson_logpmf(A, LA)) * tau(H, A, LH, LA, rho)
    M = np.clip(M, 0.0, None)
    out: NDArray[np.float64] = M / M.sum()
    return out


# --------------------------------------------------------------------------- markets
def one_x_two(M: NDArray[np.float64]) -> dict[str, float]:
    return {
        "HOME": float(np.tril(M, -1).sum()),
        "DRAW": float(np.trace(M)),
        "AWAY": float(np.triu(M, 1).sum()),
    }


def double_chance(M: NDArray[np.float64]) -> dict[str, float]:
    p = one_x_two(M)
    return {
        "HOME_OR_DRAW": p["HOME"] + p["DRAW"],
        "HOME_OR_AWAY": p["HOME"] + p["AWAY"],
        "DRAW_OR_AWAY": p["DRAW"] + p["AWAY"],
    }


def _total_goals(M: NDArray[np.float64]) -> NDArray[np.float64]:
    n = M.shape[0]
    tot = np.zeros(2 * n - 1)
    for h in range(n):
        for a in range(n):
            tot[h + a] += M[h, a]
    return tot


def over_under(M: NDArray[np.float64], line: float) -> dict[str, float]:
    if line != math.floor(line) + 0.5:
        raise ValueError("over/under lines must be half-goal (x.5)")
    tot = _total_goals(M)
    over = float(tot[math.ceil(line) :].sum())
    return {"OVER": over, "UNDER": 1.0 - over}


def btts(M: NDArray[np.float64]) -> dict[str, float]:
    yes = float(M[1:, 1:].sum())
    return {"YES": yes, "NO": 1.0 - yes}


def _goal_diff(M: NDArray[np.float64]) -> dict[int, float]:
    n = M.shape[0]
    d: dict[int, float] = {}
    for h in range(n):
        for a in range(n):
            d[h - a] = d.get(h - a, 0.0) + float(M[h, a])
    return d


def asian_handicap(M: NDArray[np.float64], home_line: float) -> dict[str, float]:
    """Settlement distribution for a HOME bet at `home_line` (e.g. −0.5, −0.75, +1).

    Quarter lines are split into two half-stakes on the adjacent lines.
    Returns probabilities of WIN, HALF_WIN, PUSH, HALF_LOSS, LOSS (sum = 1).
    """
    if (home_line * 4) % 1 != 0:
        raise ValueError("AH lines must be multiples of 0.25")
    is_quarter = (home_line * 2) % 1 != 0
    halves = [home_line - 0.25, home_line + 0.25] if is_quarter else [home_line, home_line]
    out = {"WIN": 0.0, "HALF_WIN": 0.0, "PUSH": 0.0, "HALF_LOSS": 0.0, "LOSS": 0.0}
    for diff, p in _goal_diff(M).items():
        res = [np.sign(diff + ln) for ln in halves]  # +1 win, 0 push, −1 loss per half
        score = sum(res)
        if score == 2:
            out["WIN"] += p
        elif score == -2:
            out["LOSS"] += p
        elif score == 0 and res[0] == 0:
            out["PUSH"] += p
        elif score == 1:
            out["HALF_WIN"] += p
        elif score == -1:
            out["HALF_LOSS"] += p
        else:  # one half won, the other lost → impossible for adjacent quarter lines
            out["PUSH"] += p
    return out


def ah_fair_win_probability(dist: dict[str, float]) -> float:
    """Push-adjusted break-even probability: decimal odds O are fair iff
    E[return] = 1, i.e. O = (1 − PUSH − ½·HALF) / (WIN + ½·HALF_WIN)."""
    stake_at_risk = 1.0 - dist["PUSH"] - 0.5 * (dist["HALF_WIN"] + dist["HALF_LOSS"])
    effective_win = dist["WIN"] + 0.5 * dist["HALF_WIN"]
    return effective_win / stake_at_risk if stake_at_risk > 0 else float("nan")


def correct_score_top(M: NDArray[np.float64], k: int = 5) -> list[dict[str, float | str]]:
    flat = [(f"{h}-{a}", float(M[h, a])) for h in range(M.shape[0]) for a in range(M.shape[1])]
    flat.sort(key=lambda t: t[1], reverse=True)
    return [{"score": s, "probability": p} for s, p in flat[:k]]


def team_totals(
    M: NDArray[np.float64], lines: Sequence[float] = (0.5, 1.5, 2.5)
) -> dict[str, dict[str, float]]:
    home_marg, away_marg = M.sum(axis=1), M.sum(axis=0)
    out: dict[str, dict[str, float]] = {}
    for side, marg in (("HOME", home_marg), ("AWAY", away_marg)):
        for ln in lines:
            over = float(marg[math.ceil(ln) :].sum())
            out[f"{side}_OU_{ln}"] = {"OVER": over, "UNDER": 1.0 - over}
    return out


def all_markets(
    lh: float, la: float, rho: float, first_half_share: float = FIRST_HALF_SHARE
) -> dict[str, Any]:
    M = score_matrix(lh, la, rho)
    M1 = score_matrix(lh * first_half_share, la * first_half_share, rho)
    return {
        "1X2": one_x_two(M),
        "DOUBLE_CHANCE": double_chance(M),
        "OU_1_5": over_under(M, 1.5),
        "OU_2_5": over_under(M, 2.5),
        "OU_3_5": over_under(M, 3.5),
        "BTTS": btts(M),
        "ASIAN_HANDICAP": {
            f"HOME_{ln:+g}": asian_handicap(M, ln)
            for ln in (-1.5, -1.0, -0.75, -0.5, -0.25, 0.0, 0.25, 0.5)
        },
        "CORRECT_SCORE_TOP5": correct_score_top(M, 5),
        "TEAM_TOTALS": team_totals(M),
        "1H_1X2": one_x_two(M1),
        "1H_OU_0_5": over_under(M1, 0.5),
        "1H_OU_1_5": over_under(M1, 1.5),
    }
