/**
 * Turns the engines' technical wording into plain language for display. The stored
 * evidence (which the AI assistant and its number checks rely on) is never changed; only
 * what is shown on screen is rewritten. Unknown text falls back to a readable version.
 */

const FEATURE_LABEL: Record<string, string> = {
  // trend and moving averages
  ema9_dist: "Price vs 9-period average",
  ema50_dist: "Price vs 50-period average",
  ema200_dist: "Price vs 200-period average",
  ema9_slope: "Short-term trend direction",
  ema200_slope: "Long-term trend direction",
  ema_stack: "Moving averages lined up",
  sma50_200: "50 vs 200-period average",
  htf_1d_ema50_dist: "Daily chart: price vs 50-day average",
  htf_4h_rsi: "4-hour chart momentum",
  structure: "Higher highs / lower lows",
  // momentum and volatility
  rsi: "Momentum (RSI)",
  rsi14: "Momentum (RSI)",
  macd_hist: "Momentum shift (MACD)",
  macd_hist_pct: "Momentum shift (MACD)",
  macd_hist_slope: "Momentum acceleration",
  adx: "Trend strength",
  di_diff: "Buyers vs sellers pressure",
  bb_pct_b: "Position within recent range",
  bb_width_pctile: "How wide the recent range is",
  atr_pct: "Typical move size",
  atr_pctile: "Volatility vs normal",
  hour_sin: "Time of day",
  hour_cos: "Time of day",
  // returns
  ret_1: "Last candle's move",
  ret_3: "Move over 3 candles",
  ret_12: "Move over 12 candles",
  ret_1d: "Change over 1 day",
  ret_5d: "Change over 1 week",
  ret_20d: "Change over 1 month",
  ret_60d: "Change over 3 months",
  gap_pct: "Opening gap",
  volume_ratio: "Trading volume vs usual",
  beta_60d: "Sensitivity to the market",
  rs_vs_spy_20d: "Performance vs the S&P 500",
  dist_52w_high: "Distance from 1-year high",
  // football
  expected_goal_diff_dc: "Expected goal difference (results)",
  expected_goal_diff_xg: "Expected goal difference (chance quality)",
  home_advantage: "Home advantage",
  home_attack_rating: "Home team's attack",
  away_attack_rating: "Away team's attack",
  home_defence_rating: "Home team's defence",
  away_defence_rating: "Away team's defence",
  bookmaker_consensus: "What the bookmakers expect",
};

const MISSING_LABEL: Record<string, string> = {
  bookmaker_odds: "Bookmaker prices",
  recent_bookmaker_odds: "Recent bookmaker prices",
  confirmed_lineups: "Confirmed line-ups",
  injury_lineup_feed: "Injury and line-up news",
  xg_coverage: "Chance-quality (xG) data",
  earnings_calendar: "Earnings dates",
  post_earnings_move_history: "How the stock moved after past earnings",
  economic_calendar: "Economic news calendar",
  fundamentals: "Company financial reports",
  sector_peer_percentiles: "Comparison with similar companies",
  spy_benchmark: "S&P 500 comparison data",
};

function humanize(code: string): string {
  const t = code.replaceAll("_", " ").trim();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

export function featureLabel(name: string): string {
  return FEATURE_LABEL[name] ?? humanize(name);
}

export function missingLabel(code: string): string {
  if (MISSING_LABEL[code]) return MISSING_LABEL[code];
  let m = code.match(/^higher_timeframe_context_(\w+)$/);
  if (m) return `Longer-term (${m[1]}) price history`;
  m = code.match(/^price_history_depth \((\d+)\/(\d+) (.+)\)$/);
  if (m) return `Not enough price history (${m[1]} of the ${m[2]} ${m[3]} needed)`;
  return humanize(code);
}

/** Why no forecast was issued, in plain words. */
export function abstentionText(reason: string | null | undefined): string {
  if (!reason) return "There was not enough to go on for a reliable forecast.";
  let m = reason.match(/^Data quality ([\d.]+) below minimum ([\d.]+)$/);
  if (m) {
    return `Not enough reliable, up-to-date data right now (data quality ${Math.round(Number(m[1]) * 100)}%, at least ${Math.round(Number(m[2]) * 100)}% is needed).`;
  }
  m = reason.match(/^High-impact binary event within 2h: (.+)$/);
  if (m) return `A major economic release is due within 2 hours (${m[1]}). Prices can jump unpredictably around it.`;
  if (/^No validated (FX|stock) model deployed for horizon/.test(reason)) return "There is no tested model for this time frame yet.";
  m = reason.match(/^No team-strength ratings for competition (.+)$/);
  if (m) return "We don't rate the teams in this competition yet, and there are no bookmaker prices to fall back on.";
  if (/^Insufficient rating history|^Not enough recent matches/.test(reason)) return "One or both teams haven't played enough recent matches to be rated (for example, newly promoted teams).";
  if (/separation threshold/.test(reason)) return "No outcome is clearly more likely than the others.";
  if (/No probability distribution available/.test(reason)) return "The model could not produce chances for this one.";
  return reason;
}

/** Conflicting signals and invalidation lines, with market jargon replaced. */
export function signalText(s: string): string {
  return s
    .replace(/de-vigged market/g, "bookmakers' fair odds")
    .replace(/\(\s*[−-]1σ\s*\)/g, "(bottom of the likely range)")
    .replace(/\(\s*\+1σ\s*\)/g, "(top of the likely range)")
    .replace(/\(\s*[−-]2σ\s*\)/g, "(far below the likely range)")
    .replace(/\(\s*\+2σ\s*\)/g, "(far above the likely range)")
    .replace(/before expiry/g, "before the forecast ends")
    .replace(/model's favoured selection/g, "the outcome the model favours")
    .replace(/\bModel (HOME|DRAW|AWAY)\b/g, (_, o: string) => `Model gives ${o === "HOME" ? "a home win" : o === "AWAY" ? "an away win" : "a draw"}`);
}
