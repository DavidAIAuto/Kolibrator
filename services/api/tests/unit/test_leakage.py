"""Zero look-ahead guarantees (spec §1.4)."""

import uuid
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd
from sqlalchemy.dialects import postgresql

from app.engines.forex import features as F
from app.engines.forex.engine import completed_bars
from app.engines.sports import features as sf
from app.engines.stocks import fundamentals as fd
from app.engines.stocks import technicals as tc
from app.schemas.market import FundamentalSnapshot
from tests.helpers import resample_ohlc, synthetic_ohlc


# ------------------------------------------------------------------ fundamentals
def _snap(period_end: str, filing: str, eps: float) -> FundamentalSnapshot:
    return FundamentalSnapshot(
        period_end=date.fromisoformat(period_end),
        filing_date=date.fromisoformat(filing),
        period_type="Q2",
        revenue=100.0,
        eps_diluted=eps,
    )


def test_fundamentals_filter_on_filing_date_not_period_end() -> None:
    snaps = [
        _snap("2026-06-30", "2026-08-01", 2.0),  # quarter ended but NOT yet filed on as_of
        _snap("2026-03-31", "2026-05-01", 1.5),
    ]
    as_of = date(2026, 7, 15)  # after period_end of Q2, before its filing
    pit = fd.point_in_time(snaps, as_of)
    assert [s.period_end.isoformat() for s in pit] == ["2026-03-31"]
    assert fd.point_in_time(snaps, date(2026, 8, 1))[0].eps_diluted == 2.0  # inclusive


def test_fundamentals_sql_uses_filing_date_predicate() -> None:
    q = fd.point_in_time_query(uuid.uuid4(), date(2026, 7, 15))
    sql = str(q.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))  # type: ignore[no-untyped-call]
    where = sql.split("WHERE", 1)[1].split("ORDER BY")[0]
    assert "stock_fundamentals.filing_date <= '2026-07-15'" in where
    assert "period_end" not in where


# ------------------------------------------------------------------ sports
KICKOFF = datetime(2026, 11, 22, 15, 0, tzinfo=UTC)


def _tm(team: str, days_before: float, xg: float) -> sf.TeamMatch:
    return sf.TeamMatch(team, "OPP", KICKOFF - timedelta(days=days_before), True, 1, 1, xg, 1.0)


def test_pre_match_excludes_kickoff_and_later() -> None:
    rows = [_tm("A", 7, 1.0), _tm("A", 0, 9.9), _tm("A", -3, 9.9)]
    assert [r.xg_for for r in sf.pre_match_only(rows, KICKOFF)] == [1.0]


def test_rolling_xg_unaffected_by_post_kickoff_rows() -> None:
    past = [_tm("A", d, 1.0 + 0.1 * d) for d in range(3, 40, 4)]
    future = [_tm("A", -d, 5.0) for d in (0, 1, 7)]  # includes the match itself
    before = sf.rolling_xg(past, "A", KICKOFF)
    after = sf.rolling_xg(past + future, "A", KICKOFF)
    assert before is not None and before == after


def test_rest_days_only_look_backwards() -> None:
    rows = [_tm("A", 4, 1.0), _tm("A", -2, 1.0)]
    assert sf.rest_days(rows, "A", KICKOFF) == 4.0


# ------------------------------------------------------------------ forex
def _prefix_invariant(full: pd.DataFrame, prefix: pd.DataFrame) -> None:
    common = prefix.index
    a, b = full.loc[common], prefix
    pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-10, atol=1e-12)


def test_forex_base_features_have_no_lookahead() -> None:
    df = synthetic_ohlc(900, "1h", seed=3)
    full = F.base_features(df, intraday=True)
    prefix = F.base_features(df.iloc[:700], intraday=True)
    _prefix_invariant(full, prefix)


def test_forex_mtf_features_have_no_lookahead() -> None:
    h1 = synthetic_ohlc(24 * 120, "1h", seed=5)
    frames = {
        "1h": h1,
        "4h": resample_ohlc(h1, "4h"),
        "1d": resample_ohlc(h1, "1D"),
        "15m": synthetic_ohlc(10, "15min"),
    }
    cut = h1.index[2000]
    trunc = {tf: df[df.index <= cut] for tf, df in frames.items()}
    full = F.build_features(frames, "1h")
    part = F.build_features(trunc, "1h")
    # HTF bars still open at `cut` are dropped by completed_bars in production; here we
    # compare only rows whose HTF context was already closed in the truncated set.
    safe = part.index[F.dt_index(part) + F.TF_DELTA["1h"] <= (cut - pd.Timedelta(days=1))]
    _prefix_invariant(full.loc[safe], part.loc[safe])


def test_htf_context_joined_on_bar_close_not_open() -> None:
    h1 = synthetic_ohlc(24 * 60, "1h", seed=9)
    d1 = resample_ohlc(h1, "1D")
    feats = F.build_features({"1h": h1, "1d": d1, "4h": resample_ohlc(h1, "4h")}, "1h")
    ctx = F.htf_context(d1, "1d")
    # The 1h bar opening 2024-02-01 10:00 closes 11:00 that day: the daily bar for
    # 2024-02-01 is still open, so the context must come from the 2024-01-31 daily bar.
    row = feats.loc[pd.Timestamp("2024-02-01 10:00", tz="UTC")]
    expected = ctx.loc[pd.Timestamp("2024-02-01 00:00", tz="UTC")]  # = Jan-31 bar close
    assert row["htf_1d_rsi"] == expected["htf_1d_rsi"]
    after = ctx.loc[pd.Timestamp("2024-02-02 00:00", tz="UTC")]
    assert row["htf_1d_rsi"] != after["htf_1d_rsi"]


def test_completed_bars_drops_in_progress_bar() -> None:
    df = synthetic_ohlc(10, "1h", start="2026-11-21 00:00")
    as_of = datetime(2026, 11, 21, 9, 30, tzinfo=UTC)  # 09:00 bar still forming
    kept = completed_bars(df, "1h", as_of)
    assert kept.index[-1] == pd.Timestamp("2026-11-21 08:00", tz="UTC")


def test_labels_are_never_features() -> None:
    df = synthetic_ohlc(400, "1h")
    feats = F.base_features(df, intraday=True)
    lab = F.make_labels(df)
    for col in feats.columns:
        corr = feats[col].corr(lab)
        assert not (np.isfinite(corr) and abs(corr) > 0.99), col


# ------------------------------------------------------------------ stocks
def test_stock_technicals_have_no_lookahead() -> None:
    d = synthetic_ohlc(700, "1D", seed=4, price=150.0, vol=0.015, volume=True)
    spy = synthetic_ohlc(700, "1D", seed=8, price=450.0, vol=0.01, volume=True)
    full = tc.technical_features(d, spy)
    part = tc.technical_features(d.iloc[:500], spy.iloc[:500])
    _prefix_invariant(full, part)


def test_completed_daily_respects_us_close() -> None:
    d = synthetic_ohlc(5, "1D", start="2026-11-16")
    kept = tc.completed_daily(d, pd.Timestamp("2026-11-20 15:00", tz="UTC"))
    assert kept.index[-1] == pd.Timestamp("2026-11-19", tz="UTC")
