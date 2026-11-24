"use client";

import { CalendarClock, Loader2, TrendingUp } from "lucide-react";
import { useMemo, useState } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { AnalysisResult } from "@/components/prediction/AnalysisResult";
import { KV } from "@/components/prediction/KeyValue";
import { ProbabilityBar } from "@/components/prediction/ProbabilityBar";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { AnalyzeResponse, FixtureOut } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

interface ValueRow {
  market: string; selection: string; model_probability: number; market_fair_probability: number | null;
  best_odds: number | null; best_bookmaker: string | null; ev_pct: number | null; is_value_opportunity: boolean;
}

export default function SportsPage() {
  const { data: fixtures, loading, error } = useApi<FixtureOut[]>("/api/v1/sports/fixtures?days=7");
  const [sel, setSel] = useState<FixtureOut | null>(null);
  const [res, setRes] = useState<AnalyzeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const grouped = useMemo(() => {
    const g = new Map<string, FixtureOut[]>();
    for (const f of fixtures ?? []) g.set(f.league_name, [...(g.get(f.league_name) ?? []), f]);
    return [...g.entries()];
  }, [fixtures]);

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

  return (
    <>
      <PageHeader title="Sports Intelligence" description="Time-decayed Dixon-Coles score matrix blended with rolling xG; all markets derived from one coherent matrix and compared to power-de-vigged odds." />
      <div className="grid gap-4 lg:grid-cols-[320px_1fr]">
        <Card className="h-fit">
          <CardHeader title={<span className="flex items-center gap-2"><CalendarClock className="h-4 w-4 text-brand" /> Next 7 days</span>} />
          <div className="max-h-[70vh] overflow-y-auto">
            {loading && <p className="p-4 text-sm text-muted">Loading fixtures…</p>}
            {error && <p className="p-4 text-sm text-bear">{error}</p>}
            {!loading && !error && grouped.length === 0 && (
              <p className="p-4 text-sm text-muted">No upcoming fixtures stored. Run the sports sync (API-Football key required): <code className="num text-xs">make train-sports</code></p>
            )}
            {grouped.map(([league, list]) => (
              <div key={league}>
                <p className="sticky top-0 bg-surface px-4 py-1.5 text-[10px] font-semibold uppercase tracking-widest text-muted/80">{league}</p>
                {list.map((f) => (
                  <button key={f.id} onClick={() => analyze(f)} className={cn("flex w-full items-center justify-between gap-2 border-t border-border px-4 py-2 text-left text-sm hover:bg-surface-hover", sel?.id === f.id && "bg-brand/10")}>
                    <span className="min-w-0"><span className="block truncate">{f.home}</span><span className="block truncate text-muted">{f.away}</span></span>
                    <span className="num shrink-0 text-right text-[11px] text-muted">{new Date(f.kickoff_at).toLocaleDateString(undefined, { weekday: "short" })}<br />{new Date(f.kickoff_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span>
                  </button>
                ))}
              </div>
            ))}
          </div>
        </Card>

        <div className="min-w-0">
          {!sel && <Card className="p-8 text-center text-sm text-muted">Select a fixture to run the pre-match engine.</Card>}
          {busy && <Card className="flex items-center gap-2 p-6 text-sm text-muted"><Loader2 className="h-4 w-4 animate-spin" /> Fitting markets for {sel?.home} vs {sel?.away}…</Card>}
          {err && <Card className="border-bear/40 p-4 text-sm text-bear">{err}</Card>}
          {res && (
            <AnalysisResult res={res}>
              <div className="grid gap-4 xl:grid-cols-3">
                <Card>
                  <CardHeader title="Goals model" subtitle="Expected goal rates (λ)" />
                  <div className="p-4"><KV rows={[
                    ["λ home", dm.lambda_home?.toFixed(3)], ["λ away", dm.lambda_away?.toFixed(3)],
                    ["λ Dixon-Coles", dm.lambda_dixon_coles?.map((x: number) => x.toFixed(2)).join(" / ")],
                    ["λ xG", dm.lambda_xg ? dm.lambda_xg.map((x: number) => x.toFixed(2)).join(" / ") : "no xG coverage"],
                    ["ρ (low-score)", dm.rho?.toFixed(3)], ["Home adv. γ", dm.home_advantage?.toFixed(3)],
                    ["Rest days", dm.rest_days ? `${dm.rest_days.home?.toFixed?.(1) ?? "?"} / ${dm.rest_days.away?.toFixed?.(1) ?? "?"}` : "—"],
                  ]} /></div>
                </Card>
                <Card className="xl:col-span-2">
                  <CardHeader title="Derived markets" subtitle="All from the same 9×9 score matrix" />
                  <div className="grid gap-4 p-4 sm:grid-cols-2">
                    {(["OU_1_5", "OU_2_5", "OU_3_5", "BTTS", "1H_1X2", "DOUBLE_CHANCE"] as const).map((k) => mk[k] && (
                      <div key={k}><p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">{k.replaceAll("_", " ")}</p><ProbabilityBar probabilities={mk[k]} /></div>
                    ))}
                    {mk.CORRECT_SCORE_TOP5 && (
                      <div className="sm:col-span-2">
                        <p className="mb-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted">Correct score (top 5)</p>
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
              <Card>
                <CardHeader title={<span className="flex items-center gap-2"><TrendingUp className="h-4 w-4 text-bull" /> Value vs market</span>} subtitle="EV = p_model × best odds − 1 · flagged only if EV ≥ 4%, data quality ≥ 0.75, p ≥ 15%" />
                {value.length === 0 ? <p className="p-4 text-sm text-muted">No bookmaker odds captured for this fixture.</p> : (
                  <div className="overflow-x-auto">
                    <table className="num w-full text-sm">
                      <thead className="text-[11px] uppercase tracking-wider text-muted"><tr className="border-b border-border">
                        {["Market", "Pick", "Model", "Fair mkt", "Best odds", "Book", "EV"].map((h) => <th key={h} className="px-4 py-2 text-left font-medium">{h}</th>)}
                      </tr></thead>
                      <tbody>
                        {value.map((r) => (
                          <tr key={r.market + r.selection} className={cn("border-b border-border/60", r.is_value_opportunity && "bg-bull/10")}>
                            <td className="px-4 py-2 text-muted">{r.market}</td><td className="px-4 py-2">{r.selection}</td>
                            <td className="px-4 py-2">{pct(r.model_probability)}</td><td className="px-4 py-2 text-muted">{pct(r.market_fair_probability)}</td>
                            <td className="px-4 py-2">{r.best_odds?.toFixed(2) ?? "—"}</td><td className="px-4 py-2 text-muted">{r.best_bookmaker ?? "—"}</td>
                            <td className={cn("px-4 py-2 font-semibold", r.ev_pct == null ? "text-muted" : r.ev_pct > 0 ? "text-bull" : "text-bear")}>{r.ev_pct == null ? "—" : `${r.ev_pct > 0 ? "+" : ""}${r.ev_pct.toFixed(1)}%`}{r.is_value_opportunity && " ★"}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            </AnalysisResult>
          )}
        </div>
      </div>
    </>
  );
}
