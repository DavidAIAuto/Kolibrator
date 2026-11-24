"use client";

import { Loader2, Play } from "lucide-react";
import { useMemo, useState } from "react";
import { CandlestickChart, type PriceLevel } from "@/components/charts/CandlestickChart";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import { PageHeader } from "@/components/layout/PageHeader";
import { AnalysisResult } from "@/components/prediction/AnalysisResult";
import { KV } from "@/components/prediction/KeyValue";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { AnalyzeResponse, InstrumentOut } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";

const HORIZONS = ["15m", "1h", "4h", "1d", "1w"] as const;
type Horizon = (typeof HORIZONS)[number];
type Lv = { price: number; touches: number };

export default function ForexPage() {
  const { data: pairs } = useApi<InstrumentOut[]>("/api/v1/instruments?domain=FOREX");
  const [symbol, setSymbol] = useState("EUR/USD");
  const [horizon, setHorizon] = useState<Horizon>("1h");
  const [res, setRes] = useState<AnalyzeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function analyze() {
    setBusy(true);
    setErr(null);
    try {
      setRes(await apiJson<AnalyzeResponse>("/api/v1/engines/forex/analyze", { method: "POST", body: JSON.stringify({ symbol, horizon }) }));
    } catch (e) {
      setErr(e instanceof ApiError ? e.detail : "Analysis failed");
    } finally {
      setBusy(false);
    }
  }

  const dm = (res?.evidence_pack.domain_metrics ?? {}) as Record<string, unknown>;
  const levels = useMemo<PriceLevel[]>(() => {
    if (!res) return [];
    const dm = res.evidence_pack.domain_metrics as Record<string, unknown>;
    const out: PriceLevel[] = [];
    for (const s of (dm.support_levels as Lv[] | undefined) ?? []) out.push({ price: s.price, label: `S ×${s.touches}`, kind: "support" });
    for (const r of (dm.resistance_levels as Lv[] | undefined) ?? []) out.push({ price: r.price, label: `R ×${r.touches}`, kind: "resistance" });
    const er = res.evidence_pack.domain_metrics.expected_range as Record<string, number> | null | undefined;
    if (er) {
      out.push({ price: er.upper_1sigma, label: "+1σ", kind: "band1" }, { price: er.lower_1sigma, label: "−1σ", kind: "band1" });
      out.push({ price: er.upper_2sigma, label: "+2σ", kind: "band2" }, { price: er.lower_2sigma, label: "−2σ", kind: "band2" });
    }
    if (typeof dm.invalidation_level === "number") out.push({ price: dm.invalidation_level, label: "invalidation", kind: "invalidation" });
    return out;
  }, [res]);

  return (
    <>
      <PageHeader
        title="Forex Intelligence"
        description="Multi-timeframe probabilistic direction (UP / RANGE / DOWN vs 0.35·ATR), volatility cone and S/R structure."
      />
      <Card className="mb-4 flex flex-wrap items-center gap-3 p-3">
        <select
          value={symbol}
          onChange={(e) => setSymbol(e.target.value)}
          className="num h-9 rounded-md border border-border bg-canvas px-2 text-sm"
          aria-label="Currency pair"
        >
          {(pairs ?? [{ symbol: "EUR/USD", asset_class_tier: "MAJOR" } as InstrumentOut]).map((p) => (
            <option key={p.symbol} value={p.symbol}>{p.symbol} · {p.asset_class_tier}</option>
          ))}
        </select>
        <Segmented options={HORIZONS} value={horizon} onChange={setHorizon} />
        <Button onClick={analyze} disabled={busy} size="sm">
          {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />} Analyze
        </Button>
        {err && <span className="text-sm text-bear">{err}</span>}
      </Card>

      {res && (
        <AnalysisResult res={res}>
          <div className="grid gap-4 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader
                title={`${symbol} · ${horizon}`}
                subtitle="Completed bars only · S/R clusters, ±1σ/±2σ cone, invalidation"
                right={<FreshnessBadge status={res.evidence_pack.freshness} timestamp={res.evidence_pack.as_of_timestamp} />}
              />
              <div className="p-2">
                {res.chart ? <CandlestickChart bars={res.chart.bars} levels={levels} /> : <p className="p-6 text-sm text-muted">No price data available.</p>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Scenario" subtitle="Deterministic engine metrics" />
              <div className="p-4">
                <KV rows={[
                  ["Last close", (dm.last_close as number | undefined)?.toFixed(5)],
                  ["ATR(14)", (dm.atr14 as number | undefined)?.toFixed(5)],
                  ["Target threshold", (dm.target_threshold as number | undefined)?.toFixed(5)],
                  ["Pivot", (dm.pivot as number | undefined)?.toFixed(5)],
                  ["Volatility regime", dm.volatility_regime as string],
                  ["Vol model", dm.volatility_model as string],
                  ["Structure", dm.market_structure as string],
                  ["MTF alignment", (dm.mtf_alignment_score as number | undefined)?.toFixed(2)],
                  ["RSI(14)", (dm.rsi14 as number | undefined)?.toFixed(1)],
                  ["ADX(14)", (dm.adx14 as number | undefined)?.toFixed(1)],
                  ["Invalidation", (dm.invalidation_level as number | undefined)?.toFixed(5)],
                  ["Implied R:R", (dm.implied_rr_ratio as number | undefined)?.toFixed(2)],
                  ["Est. spread", (dm.estimated_spread as number | undefined)?.toFixed(5)],
                ]} />
              </div>
            </Card>
          </div>
          {res.evidence_pack.upcoming_catalysts.length > 0 && (
            <Card>
              <CardHeader title="Upcoming catalysts" subtitle="High-impact events for either currency" />
              <ul className="divide-y divide-border">
                {res.evidence_pack.upcoming_catalysts.map((c, i) => (
                  <li key={i} className="flex justify-between px-4 py-2 text-sm">
                    <span>{String(c.currency)} · {String(c.event)}</span>
                    <span className="num text-muted">{new Date(String(c.scheduled_at)).toLocaleString()}</span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </AnalysisResult>
      )}
    </>
  );
}
