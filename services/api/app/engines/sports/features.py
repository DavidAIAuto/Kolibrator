"""Pre-match contextual features: rolling xG, rest days, key-player absences.

ANTI-LEAKAGE (spec §1.4): every function takes `as_of` and only uses matches whose
kickoff is strictly before it. Post-kickoff stats can never enter a pre-match forecast.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

MAX_ABSENCE_ADJ = 0.18
REST_PENALTY = 0.94  # attack multiplier for the fatigued side
REST_BOOST = 1.03  # attack multiplier for the rested opponent
DC_BLEND_WEIGHT = 0.6  # λ = 0.6·λ_DC + 0.4·λ_xG when xG coverage exists
MIN_XG_MATCHES = 5


@dataclass(frozen=True)
class TeamMatch:
    team: str
    opponent: str
    kickoff_at: datetime
    is_home: bool
    goals_for: int
    goals_against: int
    xg_for: float | None
    xg_against: float | None


def pre_match_only(rows: Sequence[TeamMatch], as_of: datetime) -> list[TeamMatch]:
    return [r for r in rows if r.kickoff_at < as_of]


@dataclass(frozen=True)
class XgRates:
    xg_for: float
    xg_against: float
    n: int


def rolling_xg(
    rows: Sequence[TeamMatch], team: str, as_of: datetime, n: int = 10, xi: float = 0.0025
) -> XgRates | None:
    """Time-decayed mean xG for/against over the team's last `n` matches before as_of."""
    hist = sorted(
        (
            r
            for r in pre_match_only(rows, as_of)
            if r.team == team and r.xg_for is not None and r.xg_against is not None
        ),
        key=lambda r: r.kickoff_at,
    )[-n:]
    if len(hist) < MIN_XG_MATCHES:
        return None
    w = [math.exp(-xi * (as_of - r.kickoff_at).days) for r in hist]
    sw = sum(w)
    xf = sum(wi * (r.xg_for or 0.0) for wi, r in zip(w, hist, strict=True)) / sw
    xa = sum(wi * (r.xg_against or 0.0) for wi, r in zip(w, hist, strict=True)) / sw
    return XgRates(xf, xa, len(hist))


def xg_lambdas(home: XgRates, away: XgRates, league_avg_xg: float) -> tuple[float, float]:
    """Multiplicative attack×defence model on xG: λ_h = xGF_h · xGA_a / league_avg."""
    if league_avg_xg <= 0:
        raise ValueError("league average xG must be positive")
    return (
        home.xg_for * away.xg_against / league_avg_xg,
        away.xg_for * home.xg_against / league_avg_xg,
    )


def league_avg_xg(rows: Sequence[TeamMatch], as_of: datetime) -> float | None:
    vals = [r.xg_for for r in pre_match_only(rows, as_of) if r.xg_for is not None]
    return sum(vals) / len(vals) if len(vals) >= 30 else None


def blend(
    dc: tuple[float, float], xg: tuple[float, float] | None, w_dc: float = DC_BLEND_WEIGHT
) -> tuple[float, float]:
    if xg is None:
        return dc
    return w_dc * dc[0] + (1 - w_dc) * xg[0], w_dc * dc[1] + (1 - w_dc) * xg[1]


def rest_days(rows: Sequence[TeamMatch], team: str, kickoff: datetime) -> float | None:
    prior = [r.kickoff_at for r in rows if r.team == team and r.kickoff_at < kickoff]
    if not prior:
        return None
    return (kickoff - max(prior)).total_seconds() / 86400.0


def rest_adjustment(
    lh: float, la: float, rest_home: float | None, rest_away: float | None
) -> tuple[float, float, str | None]:
    """Asymmetry rule: a side with < 3 days rest vs an opponent with ≥ 6 days."""
    if rest_home is None or rest_away is None:
        return lh, la, None
    if rest_home < 3 and rest_away >= 6:
        return lh * REST_PENALTY, la * REST_BOOST, "Home side short rest vs rested opponent"
    if rest_away < 3 and rest_home >= 6:
        return lh * REST_BOOST, la * REST_PENALTY, "Away side short rest vs rested opponent"
    return lh, la, None


@dataclass(frozen=True)
class Absence:
    player: str
    status: str  # OUT | DOUBTFUL
    xg_share: float  # player's share of team xG (or goals) contribution, 0..1


def absence_adjustment(lam: float, absences: Sequence[Absence]) -> tuple[float, float]:
    """Scale attacking λ by the absent players' contribution share (DOUBTFUL × 0.5),
    capped at an 18% reduction. Returns (adjusted λ, applied reduction)."""
    share = sum(
        a.xg_share * (1.0 if a.status == "OUT" else 0.5 if a.status == "DOUBTFUL" else 0.0)
        for a in absences
    )
    reduction = min(MAX_ABSENCE_ADJ, max(0.0, share))
    return lam * (1.0 - reduction), reduction
