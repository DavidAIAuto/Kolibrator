"use client";

import { CalendarClock, Loader2, Search, TrendingUp } from "lucide-react";
import { useMemo, useState } from "react";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import { PageHeader } from "@/components/layout/PageHeader";
import { AnalysisResult } from "@/components/prediction/AnalysisResult";
import { KV } from "@/components/prediction/KeyValue";
import { ProbabilityBar } from "@/components/prediction/ProbabilityBar";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { AnalyzeResponse, FixtureOut, FreshnessStatus } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { bookmakerLabel, MARKET_LABEL, OUTCOME_LABEL, pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

interface ValueRow {
  market: string; selection: string; model_probability: number; market_fair_probability: number | null;
  best_odds: number | null; best_bookmaker: string | null; ev_pct: number | null; is_value_opportunity: boolean;
}

const DAY = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short" });
const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const ALL = "ALL";

function leagueTitle(f: FixtureOut) {
  return f.league_country ? `${f.league_country} · ${f.league_name}` : f.league_name;
}

export default function SportsPage() {
  const { data: fixtures, loading, error } = useApi<FixtureOut[]>("/api/v1/sports/fixtures?days=7");
  const [league, setLeague] = useState<string>(ALL);
  const [team, setTeam] = useState("");
  const [sel, setSel] = useState<FixtureOut | null>(null);
  const [res, setRes] = useState<AnalyzeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  // Headline competitions first, then by country/name; fixtures by kick-off within each.
  const leagues = useMemo(() => {
    const m = new Map<string, FixtureOut>();
    for (const f of fixtures ?? []) if (!m.has(f.league)) m.set(f.league, f);
    return [...m.values()].sort((a, b) => a.league_priority - b.league_priority || leagueTitle(a).localeCompare(leagueTitle(b)));
  }, [fixtures]);

  const grouped = useMemo(() => {
    const q = team.trim().toLowerCase();
    const shown = (fixtures ?? []).filter(
      (f) => (league === ALL || f.league === league) && (!q || f.home.toLowerCase().includes(q) || f.away.toLowerCase().includes(q)),
    );
    return leagues
      .map((lg) => [lg, shown.filter((f) => f.league === lg.league)] as const)
      .filter(([, list]) => list.length > 0);
  }, [fixtures, leagues, league, team]);

  async function analyze(f: FixtureOut) {
    setSel(f);
    setRes(null);
    setBusy(true);
    setErr(null);
    try {
      setRes(await apiJson<AnalyzeResponse>("/api/v1/engines/sports/analyze", { method: "POST", body: JSON.stringify({ fixture_id: f.id }) }));
    } catch (e) {
      setErr(e instanceof ApiError ? e.detail : "Analysis failed");
    } finally {
      setBusy(false);
    }
  }

  const dm = (res?.evidence_pack.domain_metrics ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  const mk = dm.markets ?? {};
  const value: ValueRow[] = dm.value_table ?? [];
  const rated = dm.forecast_source === "dixon_coles_xg";

  return (
    <>
      <PageHeader
        title="Sports Intelligence"
        description="Football forecasts from team-strength ratings built on recent results and chance quality (xG), compared with what the bookmakers expect."
      />
      <div className="grid gap-4 lg:grid-cols-[340px_1fr]">
        <Card className="h-fit">
          <CardHeader
            title={<span className="flex items-center gap-2"><CalendarClock className="h-4 w-4 text-brand" /> Next 7 days</span>}
            subtitle={fixtures ? `${fixtures.length} matches · ${leagues.length} competitions` : undefined}
          />
          <div className="space-y-2 border-b border-border p-3">
            <select
              value={league}
              onChange={(e) => setLeague(e.target.value)}
              className="h-9 w-full rounded-md border border-border bg-canvas px-2 text-sm"
              aria-label="Competition"
            >
              <option value={ALL}>All competitions</option>
              {leagues.map((f) => <option key={f.league} value={f.league}>{leagueTitle(f)}</option>)}
            </select>
            <label className="flex h-9 items-center gap-2 rounded-md border border-border bg-canvas px-2 focus-within:ring-2 focus-within:ring-brand/60">
              <Search className="h-3.5 w-3.5 text-muted" />
              <input value={team} onChange={(e) => setTeam(e.target.value)} placeholder="Find a team" aria-label="Find a team" className="min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted/60" />
            </label>
          </div>
          <div className="max-h-[65vh] overflow-y-auto">
            {loading && <p className="p-4 text-sm text-muted">Loading fixtures…</p>}
            {error && <p className="p-4 text-sm text-bear">{error}</p>}
            {!loading && !error && grouped.length === 0 && (
              <p className="p-4 text-sm text-muted">
                {fixtures?.length ? "No matches for this filter." : "No upcoming fixtures yet. They are synced automatically every 3 hours."}
              </p>
            )}
            {grouped.map(([lg, list]) => (
              <div key={lg.league}>
                <p className="sticky top-0 z-10 bg-surface px-4 py-1.5 text-[10px] font-semibold uppercase tracking-widest text-muted/80">{leagueTitle(lg)}</p>
                {list.map((f) => {
                  const ko = new Date(f.kickoff_at);
                  return (
                    <button key={f.id} onClick={() => analyze(f)} className={cn("flex w-full items-center justify-between gap-2 border-t border-border px-4 py-2 text-left text-sm hover:bg-surface-hover", sel?.id === f.id && "bg-brand/10")}>
                      <span className="min-w-0"><span className="block truncate">{f.home}</span><span className="block truncate text-muted">{f.away}</span></span>
                      <span className="num shrink-0 text-right text-[11px] text-muted">{DAY.format(ko)}<br />{TIME.format(ko)}</span>
                    </button>
                  );
                })}
              </div>
            ))}
          </div>
        </Card>

        <div className="min-w-0">
          {!sel && <Card className="p-8 text-center text-sm text-muted">Pick a match to see the forecast.</Card>}
          {sel && (
            <p className="mb-3 text-sm text-muted">
              <span className="font-semibold text-fg">{sel.home} vs {sel.away}</span> · {leagueTitle(sel)} ·{" "}
              {new Date(sel.kickoff_at).toLocaleString(undefined, { weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" })}
            </p>
          )}
          {busy && <Card className="flex items-center gap-2 p-6 text-sm text-muted"><Loader2 className="h-4 w-4 animate-spin" /> Working out {sel?.home} vs {sel?.away}…</Card>}
          {err && <Card className="border-bear/40 p-4 text-sm text-bear">{err}</Card>}
          {res && (
            <AnalysisResult res={res}>
              <div className="grid gap-4 xl:grid-cols-3">
                {rated && (
                  <Card>
                    <CardHeader title="Expected goals" subtitle="Goals each side is expected to score" />
                    <div className="p-4"><KV rows={[
                      [sel?.home ?? "Home", dm.lambda_home?.toFixed(2)],
                      [sel?.away ?? "Away", dm.lambda_away?.toFixed(2)],
                      ["From recent results", dm.lambda_dixon_coles?.map((x: number) => x.toFixed(2)).join(" – ")],
                      ["From chance quality (xG)", dm.lambda_xg ? dm.lambda_xg.map((x: number) => x.toFixed(2)).join(" – ") : "not available"],
                      ["Days of rest", dm.rest_days ? `${dm.rest_days.home?.toFixed?.(0) ?? "?"} – ${dm.rest_days.away?.toFixed?.(0) ?? "?"}` : "—"],
                    ]} /></div>
                  </Card>
                )}
                <Card className={rated ? "xl:col-span-2" : "xl:col-span-3"}>
                  <CardHeader title="Other markets" subtitle={rated ? "All worked out from the same scoreline model" : "From the bookmakers' prices"} />
                  <div className="grid gap-4 p-4 sm:grid-cols-2">
                    {(["OU_2_5", "BTTS", "OU_1_5", "OU_3_5", "1H_1X2", "DOUBLE_CHANCE"] as const).map((k) => mk[k] && (
                      <div key={k}><p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">{MARKET_LABEL[k]}</p><ProbabilityBar probabilities={mk[k]} /></div>
                    ))}
                    {mk.CORRECT_SCORE_TOP5 && (
                      <div className="sm:col-span-2">
                        <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">Most likely scores</p>
                        <div className="flex flex-wrap gap-2">
                          {mk.CORRECT_SCORE_TOP5.map((c: { score: string; probability: number }) => (
                            <span key={c.score} className="num rounded border border-border px-2 py-1 text-xs">{c.score} <span className="text-muted">{pct(c.probability)}</span></span>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </Card>
              </div>
              {rated && (
                <Card>
                  <CardHeader
                    title={<span className="flex items-center gap-2"><TrendingUp className="h-4 w-4 text-bull" /> Model vs bookmakers</span>}
                    subtitle="★ marks a price the model rates at least 4% better than fair (only when data quality is good). Simulation only, not betting advice."
                    right={
                      dm.odds_freshness && (
                        <FreshnessBadge
                          status={dm.odds_freshness as FreshnessStatus}
                          timestamp={(res.evidence_pack.provider_timestamps as Record<string, string>).bookmaker_odds ?? null}
                        />
                      )
                    }
                  />
                  {value.length === 0 ? <p className="p-4 text-sm text-muted">No bookmaker prices available for this match yet.</p> : (
                    <div className="overflow-x-auto">
                      <table className="num w-full text-sm">
                        <thead className="text-[11px] uppercase tracking-wider text-muted"><tr className="border-b border-border">
                          {["Market", "Pick", "Model", "Bookmakers' fair", "Best price", "Where", "Edge"].map((h) => <th key={h} className="px-4 py-2 text-left font-medium">{h}</th>)}
                        </tr></thead>
                        <tbody>
                          {value.map((r) => (
                            <tr key={r.market + r.selection} className={cn("border-b border-border/60", r.is_value_opportunity && "bg-bull/10")}>
                              <td className="px-4 py-2 text-muted">{MARKET_LABEL[r.market] ?? r.market}</td>
                              <td className="px-4 py-2">{OUTCOME_LABEL[r.selection] ?? r.selection}</td>
                              <td className="px-4 py-2">{pct(r.model_probability)}</td><td className="px-4 py-2 text-muted">{pct(r.market_fair_probability)}</td>
                              <td className="px-4 py-2">{r.best_odds?.toFixed(2) ?? "—"}</td><td className="px-4 py-2 text-muted">{bookmakerLabel(r.best_bookmaker)}</td>
                              <td className={cn("px-4 py-2 font-semibold", r.ev_pct == null ? "text-muted" : r.ev_pct > 0 ? "text-bull" : "text-bear")}>{r.ev_pct == null ? "—" : `${r.ev_pct > 0 ? "+" : ""}${r.ev_pct.toFixed(1)}%`}{r.is_value_opportunity && " ★"}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </Card>
              )}
            </AnalysisResult>
          )}
        </div>
      </div>
    </>
  );
}
