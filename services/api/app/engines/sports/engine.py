"""Sports engine: pure function (fixture context, fitted DC params, odds) → EngineResult."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast

from app.engines.common.abstention import (
    DataQuality,
    data_quality_score,
    edge_block,
    evaluate_abstention,
    model_confidence,
)
from app.engines.common.registry import ModelArtifact
from app.engines.common.result import EngineResult, accuracy_ref, round_probs
from app.engines.sports import dixon_coles as dc
from app.engines.sports import features as sf
from app.engines.sports.devig import OddsQuote, fair_probabilities, market_value_table
from app.schemas.prediction import Domain, FreshnessStatus, SignalDriver

MODEL_NAME = "dixon_coles"
SHARP_BOOKMAKER = "pinnacle"
MARKET_ONLY_CONFIDENCE_CAP = 55.0  # consensus forecasts never read as HIGH confidence


@dataclass(frozen=True)
class FixtureContext:
    fixture_id: str
    league: str
    home: str
    away: str
    home_label: str
    away_label: str
    kickoff_at: datetime
    lineup_confirmed: bool


@dataclass
class SportsInputs:
    history: Sequence[sf.TeamMatch]  # may include post-kickoff rows; engine filters
    odds_1x2: Sequence[OddsQuote] | None  # None = odds feed unavailable
    odds_ou25: Sequence[OddsQuote] | None = None
    odds_btts: Sequence[OddsQuote] | None = None
    home_absences: Sequence[sf.Absence] | None = None  # None = injury feed unavailable
    away_absences: Sequence[sf.Absence] | None = None
    odds_captured_at: datetime | None = None
    extra_missing: list[str] = field(default_factory=list)


def analyze_fixture(
    *,
    ctx: FixtureContext,
    inputs: SportsInputs,
    model: ModelArtifact | None,
    freshness: FreshnessStatus,
    provider_timestamps: dict[str, datetime],
    as_of: datetime,
    ratings_freshness: FreshnessStatus = FreshnessStatus.LIVE,
) -> EngineResult:
    """`freshness` describes the bookmaker odds; `ratings_freshness` the team-strength fit.
    Data quality is judged on whichever source the forecast actually rests on."""
    missing: list[str] = list(inputs.extra_missing)
    history = sf.pre_match_only(inputs.history, min(as_of, ctx.kickoff_at))
    params: dc.DCParams | None = model.payload.get("params", {}).get(ctx.league) if model else None
    if inputs.odds_1x2 is None or not inputs.odds_1x2:
        missing.append("bookmaker_odds")
    if inputs.home_absences is None or inputs.away_absences is None:
        missing.append("injury_lineup_feed")
    if not ctx.lineup_confirmed and ctx.kickoff_at - as_of <= timedelta(hours=2):
        missing.append("confirmed_lineups")
    eval_at = min(as_of, ctx.kickoff_at)
    lg_xg = sf.league_avg_xg(history, eval_at)
    xr_h = sf.rolling_xg(history, ctx.home, eval_at)
    xr_a = sf.rolling_xg(history, ctx.away, eval_at)
    if lg_xg is None or xr_h is None or xr_a is None:
        missing.append("xg_coverage")

    metrics: dict[str, Any] = {
        "fixture_id": ctx.fixture_id,
        "league": ctx.league,
        "kickoff_at": ctx.kickoff_at.isoformat(),
    }
    probs: dict[str, float] = {}
    sub_models: dict[str, dict[str, float]] = {}
    drivers: list[SignalDriver] = []
    conflicts: list[str] = []
    block: str | None = None

    if params is None:
        block = (
            "This competition has no league table to rate teams on (e.g. a cup between "
            "clubs from different leagues), so the forecast can only come from bookmaker "
            "prices"
        )
    elif not (params.has_team(ctx.home) and params.has_team(ctx.away)):
        block = "Not enough recent matches to rate one or both teams"
    elif model is not None:
        # Ratings without a proven edge fall back to the bookmakers' consensus below.
        block = edge_block(model.validation)

    # Fallback: without ratings, the de-vigged bookmaker consensus is the best available
    # forecast. It is labelled as such and carries no claim of an independent edge.
    market_only = False
    confidence_cap = 100.0
    if block is not None and inputs.odds_1x2:
        fair, ref_book, books = fair_probabilities(
            inputs.odds_1x2, ["HOME", "DRAW", "AWAY"], SHARP_BOOKMAKER
        )
        if fair:
            market_only = True
            confidence_cap = MARKET_ONLY_CONFIDENCE_CAP
            probs = round_probs(fair)
            sub_models["market_devigged"] = probs
            fair_ou, _, _ = fair_probabilities(inputs.odds_ou25 or [], ["OVER", "UNDER"])
            metrics.update(
                {
                    "forecast_source": "bookmaker_consensus",
                    "reference_bookmaker": ref_book,
                    "bookmaker_overround": {b: round(v, 4) for b, v in books.items()},
                    "markets": {
                        "1X2": probs,
                        **({"OU_2_5": round_probs(fair_ou)} if fair_ou else {}),
                    },
                }
            )
            drivers = [
                SignalDriver(
                    feature_name="bookmaker_consensus",
                    value=round(max(probs.values()), 4),
                    direction=max(probs, key=lambda k: probs[k]),
                    weight=1.0,
                    note=f"Bookmakers' fair prices ({ref_book}), margin removed",
                )
            ]
            conflicts.append(
                "No team ratings for this match: the chances mirror the bookmakers' prices "
                "and carry no independent model edge"
            )
            block = None
    if block is not None:
        block += ". No bookmaker prices are available yet either; they are refreshed daily."

    dq: DataQuality | None = None
    if block is None and params is not None and not market_only:
        metrics["forecast_source"] = "dixon_coles_xg"
        if inputs.odds_1x2 and freshness == FreshnessStatus.STALE:
            missing.append("recent_bookmaker_odds")
        dq = data_quality_score(ratings_freshness, "PRE_MATCH", missing)
        lam_dc = params.lambdas(ctx.home, ctx.away)
        lam_xg = sf.xg_lambdas(xr_h, xr_a, lg_xg) if (xr_h and xr_a and lg_xg) else None
        lh, la = sf.blend(lam_dc, lam_xg)
        rh = sf.rest_days(history, ctx.home, ctx.kickoff_at)
        ra = sf.rest_days(history, ctx.away, ctx.kickoff_at)
        lh, la, rest_note = sf.rest_adjustment(lh, la, rh, ra)
        red_h = red_a = 0.0
        if inputs.home_absences:
            lh, red_h = sf.absence_adjustment(lh, inputs.home_absences)
        if inputs.away_absences:
            la, red_a = sf.absence_adjustment(la, inputs.away_absences)

        markets = dc.all_markets(lh, la, params.rho, params.first_half_share)
        probs = round_probs(cast(dict[str, float], markets["1X2"]))
        sub_models["dixon_coles"] = round_probs(dc.one_x_two(dc.score_matrix(*lam_dc, params.rho)))
        if lam_xg:
            sub_models["xg_model"] = round_probs(dc.one_x_two(dc.score_matrix(*lam_xg, params.rho)))

        value_rows: list[dict[str, Any]] = []
        for mkey, quotes in (
            ("1X2", inputs.odds_1x2),
            ("OU_2_5", inputs.odds_ou25),
            ("BTTS", inputs.odds_btts),
        ):
            if not quotes:
                continue
            rows, fair, books = market_value_table(
                markets[mkey],
                quotes,
                dq.score,
                SHARP_BOOKMAKER,
            )
            if mkey == "1X2" and fair:
                sub_models["market_devigged"] = round_probs(fair)
                metrics["bookmaker_overround"] = {b: round(v, 4) for b, v in books.items()}
            value_rows += [
                {
                    "market": mkey,
                    "selection": r.selection,
                    "model_probability": round(r.model_probability, 4),
                    "market_fair_probability": None
                    if r.market_fair_probability is None
                    else round(r.market_fair_probability, 4),
                    "best_odds": r.best_odds,
                    "best_bookmaker": r.best_bookmaker,
                    "ev_pct": None if r.ev is None else round(100 * r.ev, 2),
                    "is_value_opportunity": r.is_value,
                }
                for r in rows
            ]
        metrics.update(
            {
                "lambda_home": round(lh, 4),
                "lambda_away": round(la, 4),
                "lambda_dixon_coles": [round(x, 4) for x in lam_dc],
                "lambda_xg": None if lam_xg is None else [round(x, 4) for x in lam_xg],
                "rho": round(params.rho, 4),
                "home_advantage": round(params.home_adv, 4),
                "rest_days": {"home": rh, "away": ra},
                "absence_reduction": {"home": round(red_h, 3), "away": round(red_a, 3)},
                "markets": _round_markets(markets),
                "value_table": value_rows,
                "value_opportunities": [r for r in value_rows if r["is_value_opportunity"]],
            }
        )
        drivers = _sports_drivers(params, ctx, lam_dc, lam_xg, rest_note, red_h, red_a)
        mkt = sub_models.get("market_devigged")
        if mkt:
            for sel in ("HOME", "DRAW", "AWAY"):
                gap = probs[sel] - mkt[sel]
                if abs(gap) >= 0.08:
                    conflicts.append(
                        f"Model {sel} {probs[sel]:.1%} vs de-vigged market {mkt[sel]:.1%} "
                        f"({gap:+.1%}); large disagreements often mean missing information"
                    )
        if lam_xg and abs(lam_xg[0] - lam_dc[0]) / lam_dc[0] > 0.25:
            conflicts.append("Goals-based and xG-based home attack rates differ by > 25%")

    if dq is None:  # consensus forecast rests on the odds; abstentions report the odds too
        dq = data_quality_score(
            freshness if market_only else ratings_freshness, "PRE_MATCH", missing
        )
    conf = model_confidence(
        probs or {"HOME": 1 / 3, "DRAW": 1 / 3, "AWAY": 1 / 3},
        list(sub_models.values()),
        cap=confidence_cap,
    )
    decision = evaluate_abstention(
        data_quality=dq.score, horizon="PRE_MATCH", probs=probs or None, extra_block=block
    )
    predicted = "ABSTAIN" if decision.abstained else max(probs, key=lambda k: probs[k])
    # The badge describes what the forecast is built on: the team ratings for a rating
    # forecast, the bookmaker prices for a consensus one. The odds' own age is reported
    # separately (odds_freshness) for the bookmaker comparison.
    metrics["odds_freshness"] = freshness.value
    rated = metrics.get("forecast_source") == "dixon_coles_xg"
    return EngineResult(
        domain=Domain.SPORTS,
        asset_label=f"{ctx.home_label} vs {ctx.away_label}",
        horizon="PRE_MATCH",
        market_type="1X2",
        as_of=as_of,
        expires_at=ctx.kickoff_at + timedelta(hours=3),
        freshness=ratings_freshness if rated else freshness,
        probabilities=probs,
        predicted_outcome=predicted,
        confidence=conf,
        data_quality=dq,
        abstention=decision,
        historical_accuracy=accuracy_ref(model, "Walk-forward matchweek holdout"),
        provider_timestamps=provider_timestamps,
        missing_fields=missing,
        top_drivers=drivers,
        conflicting_signals=conflicts,
        invalidation_criteria=[
            "Confirmed line-ups differ materially from expected (key attacker absent)",
            "Late odds movement > 10% against the model's favoured selection",
        ],
        domain_metrics=metrics,
        upcoming_catalysts=[{"event": "Kick-off", "scheduled_at": ctx.kickoff_at.isoformat()}],
        sub_models=sub_models,
    )


def _round_markets(m: dict[str, Any]) -> dict[str, Any]:
    def r(v: Any) -> Any:
        if isinstance(v, float):
            return round(v, 4)
        if isinstance(v, dict):
            return {k: r(x) for k, x in v.items()}
        if isinstance(v, list):
            return [r(x) for x in v]
        return v

    out: dict[str, Any] = r(m)
    return out


def _sports_drivers(
    p: dc.DCParams,
    ctx: FixtureContext,
    lam_dc: tuple[float, float],
    lam_xg: tuple[float, float] | None,
    rest_note: str | None,
    red_h: float,
    red_a: float,
) -> list[SignalDriver]:
    raw: list[tuple[str, float, Any, str]] = [
        (
            "home_attack_rating",
            p.attack[ctx.home],
            "HOME" if p.attack[ctx.home] > 0 else "AWAY",
            "Dixon-Coles attack strength α (league mean 0)",
        ),
        (
            "away_attack_rating",
            p.attack[ctx.away],
            "AWAY" if p.attack[ctx.away] > 0 else "HOME",
            "Dixon-Coles attack strength α (league mean 0)",
        ),
        ("home_advantage", p.home_adv, "HOME", "League home advantage γ (log scale)"),
        (
            "expected_goal_diff_dc",
            lam_dc[0] - lam_dc[1],
            "HOME" if lam_dc[0] > lam_dc[1] else "AWAY",
            "λ_home − λ_away from Dixon-Coles",
        ),
    ]
    if lam_xg:
        raw.append(
            (
                "expected_goal_diff_xg",
                lam_xg[0] - lam_xg[1],
                "HOME" if lam_xg[0] > lam_xg[1] else "AWAY",
                "Rolling 10-match xG differential",
            )
        )
    if rest_note:
        raw.append(("rest_asymmetry", 1.0, "AWAY" if "Home" in rest_note else "HOME", rest_note))
    if red_h or red_a:
        side = "AWAY" if red_h > red_a else "HOME"
        raw.append(
            (
                "key_player_absence",
                max(red_h, red_a),
                side,
                f"Attack λ reduced home {red_h:.0%} / away {red_a:.0%}",
            )
        )
    total = sum(abs(v) for _, v, _, _ in raw) or 1.0
    return [
        SignalDriver(
            feature_name=n,
            value=round(v, 4),
            direction=d,
            weight=round(abs(v) / total, 4),
            note=note,
        )
        for n, v, d, note in sorted(raw, key=lambda t: -abs(t[1]))
    ]
