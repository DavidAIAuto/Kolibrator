"use client";

import { CheckCircle2, Clock, MinusCircle, RefreshCw, XCircle } from "lucide-react";
import { useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { PageHeader } from "@/components/layout/PageHeader";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { MetricSummary, PerformanceResponse } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

const DOMAINS = ["ALL", "FOREX", "STOCK", "SPORTS"] as const;
const PERIODS = ["ALL TIME", "90 DAYS", "30 DAYS"] as const;
const PERIOD_DAYS: Record<(typeof PERIODS)[number], number | null> = { "ALL TIME": null, "90 DAYS": 90, "30 DAYS": 30 };
const DIMENSIONS = ["domain", "horizon", "model", "regime"] as const;
const DIM_LABEL: Record<(typeof DIMENSIONS)[number], string> = { domain: "Market", horizon: "Horizon", model: "Model version", regime: "Volatility regime" };

const SERIES = "#F97316";
const GRID = "#242936";
const AXIS_TEXT = "#8B93A7";
const SURFACE = "#12141A";

const f3 = (v: number | null | undefined) => (v == null ? "—" : v.toFixed(3));

function Tile({ label, value, sub, help }: { label: string; value: string; sub?: string; help: string }) {
  return (
    <Card className="p-4">
      <div className="text-[11px] uppercase tracking-wider text-muted">{label}</div>
      <div className="num mt-1 text-2xl font-semibold">{value}</div>
      {sub && <div className="num text-xs text-muted">{sub}</div>}
      <p className="mt-2 text-xs leading-relaxed text-muted">{help}</p>
    </Card>
  );
}

function Edge({ s }: { s: MetricSummary }) {
  if (s.beats_base_rate == null) return <span className="flex items-center gap-1 text-muted"><MinusCircle className="h-3.5 w-3.5" /> Not enough data</span>;
  return s.beats_base_rate ? (
    <span className="flex items-center gap-1 text-bull"><CheckCircle2 className="h-3.5 w-3.5" /> Beats guessing</span>
  ) : (
    <span className="flex items-center gap-1 text-bear"><XCircle className="h-3.5 w-3.5" /> No edge yet</span>
  );
}

interface BinPoint {
  confidence: number;
  accuracy: number;
  count: number;
  range: string;
}

function BinTooltip({ active, payload }: { active?: boolean; payload?: { payload: BinPoint }[] }) {
  if (!active || !payload?.length) return null;
  const b = payload[0].payload;
  return (
    <div className="rounded-md border border-border bg-surface px-3 py-2 text-xs shadow-lg">
      <div className="mb-1 font-medium">Stated chance {b.range}</div>
      <div className="num text-muted">Average stated: {pct(b.confidence)}</div>
      <div className="num text-muted">Actually right: {pct(b.accuracy)}</div>
      <div className="num text-muted">{b.count} forecasts</div>
    </div>
  );
}

export default function PerformancePage() {
  const [domain, setDomain] = useState<(typeof DOMAINS)[number]>("ALL");
  const [period, setPeriod] = useState<(typeof PERIODS)[number]>("ALL TIME");
  const [modelId, setModelId] = useState("");
  const [regime, setRegime] = useState("");
  const [dim, setDim] = useState<(typeof DIMENSIONS)[number]>("domain");

  const since = useMemo(() => {
    const d = PERIOD_DAYS[period];
    return d == null ? null : new Date(Date.now() - d * 86_400_000).toISOString().slice(0, 10);
  }, [period]);
  const params = new URLSearchParams();
  if (domain !== "ALL") params.set("domain", domain);
  if (since) params.set("since", since);
  if (modelId) params.set("model_id", modelId);
  if (regime) params.set("regime", regime);
  const { data, loading, error, reload } = useApi<PerformanceResponse>(`/api/v1/performance?${params.toString()}`);

  const points: BinPoint[] = useMemo(
    () =>
      (data?.reliability ?? [])
        .filter((b) => b.count > 0 && b.mean_confidence != null && b.accuracy != null)
        .map((b) => ({
          confidence: b.mean_confidence as number,
          accuracy: b.accuracy as number,
          count: b.count,
          range: `${Math.round(b.lower * 100)}–${Math.round(b.upper * 100)}%`,
        })),
    [data],
  );
  const o = data?.overall;
  const regimes = data?.slices.regime?.map((r) => r.key) ?? [];

  return (
    <>
      <PageHeader
        title="Prediction Performance"
        description="How the forecasts did once the outcome was known. Only forecasts the models had never seen are counted."
        right={<Button variant="outline" size="sm" onClick={reload}><RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh</Button>}
      />

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Segmented options={DOMAINS} value={domain} onChange={setDomain} />
        <Segmented options={PERIODS} value={period} onChange={setPeriod} />
        <select
          aria-label="Model version"
          value={modelId}
          onChange={(e) => setModelId(e.target.value)}
          className="h-8 rounded-md border border-border bg-canvas px-2 text-xs"
        >
          <option value="">All model versions</option>
          {data?.models.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
        </select>
        <select
          aria-label="Volatility regime"
          value={regime}
          onChange={(e) => setRegime(e.target.value)}
          className="h-8 rounded-md border border-border bg-canvas px-2 text-xs"
        >
          <option value="">All regimes</option>
          {(regime && !regimes.includes(regime) ? [regime, ...regimes] : regimes).map((r) => <option key={r} value={r}>{r}</option>)}
        </select>
        {data && data.pending_grading > 0 && (
          <span className="flex items-center gap-1 text-xs text-muted"><Clock className="h-3.5 w-3.5" /> {data.pending_grading} settled forecasts waiting to be graded</span>
        )}
      </div>

      {error && <p className="mb-4 text-sm text-bear">{error}</p>}

      {o && o.count === 0 ? (
        <Card className="p-6 text-sm text-muted">
          No graded forecasts for this selection yet. A forecast is graded automatically once its outcome is known: the next candle for forex,
          the closing price after the horizon for stocks, the final score for football.
        </Card>
      ) : (
        o && (
          <>
            <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
              <Tile label="Hit rate" value={pct(o.directional_accuracy)} sub={`${o.count} graded forecasts`} help="How often the most likely outcome was the one that happened." />
              <Tile
                label="Brier score"
                value={f3(o.brier)}
                sub={`Guessing the usual outcome: ${f3(o.base_rate_brier)}`}
                help="Accuracy of the stated chances, from 0 (perfect) to 2. Lower than the guessing number means the model adds something."
              />
              <Tile label="Log loss" value={f3(o.log_loss)} help="Like the Brier score, but punishes confident mistakes much harder. Lower is better." />
              <Tile label="Calibration error" value={pct(o.ece)} help="How far stated chances drift from reality on average. When it says 70%, it should be right about 70% of the time." />
            </div>

            <div className="mb-4 grid gap-4 xl:grid-cols-[3fr_2fr]">
              <Card className="p-4">
                <h3 className="font-semibold">Reliability: stated chance vs how often it was right</h3>
                <p className="mb-3 text-xs text-muted">
                  Each point groups forecasts by the chance they gave their pick. Points on the grey diagonal mean the chances can be taken at face
                  value. Below it means overconfident, above it means too cautious.
                </p>
                <div className="h-72" role="img" aria-label="Reliability diagram of stated chance against observed hit rate">
                  <ResponsiveContainer width="100%" height="100%">
                    <LineChart data={points} margin={{ top: 8, right: 16, bottom: 20, left: 0 }}>
                      <CartesianGrid stroke={GRID} strokeWidth={1} />
                      <XAxis
                        type="number"
                        dataKey="confidence"
                        domain={[0, 1]}
                        ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]}
                        tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
                        stroke={GRID}
                        tick={{ fill: AXIS_TEXT, fontSize: 11 }}
                        label={{ value: "Stated chance of the pick", position: "insideBottom", offset: -12, fill: AXIS_TEXT, fontSize: 11 }}
                      />
                      <YAxis
                        type="number"
                        domain={[0, 1]}
                        ticks={[0, 0.2, 0.4, 0.6, 0.8, 1]}
                        tickFormatter={(v: number) => `${Math.round(v * 100)}%`}
                        stroke={GRID}
                        tick={{ fill: AXIS_TEXT, fontSize: 11 }}
                        width={44}
                      />
                      <ReferenceLine
                        segment={[{ x: 0, y: 0 }, { x: 1, y: 1 }]}
                        stroke={AXIS_TEXT}
                        strokeWidth={1}
                        ifOverflow="hidden"
                        label={{ value: "Perfect", position: "insideTopRight", fill: AXIS_TEXT, fontSize: 11 }}
                      />
                      <Tooltip content={<BinTooltip />} cursor={{ stroke: GRID }} />
                      <Line
                        type="linear"
                        dataKey="accuracy"
                        stroke={SERIES}
                        strokeWidth={2}
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        dot={{ r: 4, fill: SERIES, stroke: SURFACE, strokeWidth: 2 }}
                        activeDot={{ r: 6, fill: SERIES, stroke: SURFACE, strokeWidth: 2 }}
                        isAnimationActive={false}
                      />
                    </LineChart>
                  </ResponsiveContainer>
                </div>
                <details className="mt-2 text-xs">
                  <summary className="cursor-pointer text-muted">Show as a table</summary>
                  <table className="num mt-2 w-full">
                    <thead className="text-muted">
                      <tr><th className="text-left font-medium">Stated chance</th><th className="text-right font-medium">Average stated</th><th className="text-right font-medium">Actually right</th><th className="text-right font-medium">Forecasts</th></tr>
                    </thead>
                    <tbody>
                      {points.map((b) => (
                        <tr key={b.range}><td>{b.range}</td><td className="text-right">{pct(b.confidence)}</td><td className="text-right">{pct(b.accuracy)}</td><td className="text-right">{b.count}</td></tr>
                      ))}
                    </tbody>
                  </table>
                </details>
              </Card>

              <Card className="p-4">
                <h3 className="font-semibold">Does it beat guessing?</h3>
                <p className="mt-1 text-sm text-muted">
                  The comparison is always guessing each market&apos;s usual outcome, for example that a home team wins as often as home teams usually do.
                </p>
                <div className="mt-4 flex items-center gap-2 text-sm"><Edge s={o} /></div>
                <p className="mt-4 text-xs text-muted">
                  Small samples swing a lot. Treat any number based on fewer than about 100 forecasts as a first impression, not a verdict.
                </p>
              </Card>
            </div>

            <Card className="overflow-x-auto">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-3">
                <h3 className="font-semibold">Breakdown</h3>
                <Segmented options={DIMENSIONS} value={dim} onChange={setDim} />
              </div>
              <table className="w-full text-sm">
                <thead className="text-[11px] uppercase tracking-wider text-muted">
                  <tr className="border-b border-border">
                    {[DIM_LABEL[dim], "Forecasts", "Hit rate", "Brier", "Guessing", "Verdict", "Calibration error"].map((h) => (
                      <th key={h} className="whitespace-nowrap px-4 py-2 text-left font-medium">{h}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="num">
                  {(data?.slices[dim] ?? []).length === 0 && (
                    <tr><td colSpan={7} className="px-4 py-6 text-muted">No data for this breakdown.</td></tr>
                  )}
                  {(data?.slices[dim] ?? []).map((row) => (
                    <tr key={row.key} className="border-b border-border/60">
                      <td className="px-4 py-2 font-sans">{row.key}</td>
                      <td className="px-4 py-2">{row.summary.count}</td>
                      <td className="px-4 py-2">{pct(row.summary.directional_accuracy)}</td>
                      <td className="px-4 py-2">{f3(row.summary.brier)}</td>
                      <td className="px-4 py-2 text-muted">{f3(row.summary.base_rate_brier)}</td>
                      <td className="px-4 py-2 font-sans"><Edge s={row.summary} /></td>
                      <td className="px-4 py-2">{pct(row.summary.ece)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </>
        )
      )}
    </>
  );
}
