"use client";

import { Loader2, Play } from "lucide-react";
import { useMemo, useState } from "react";
import { CandlestickChart, type PriceLevel } from "@/components/charts/CandlestickChart";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import { PageHeader } from "@/components/layout/PageHeader";
import { AnalysisResult } from "@/components/prediction/AnalysisResult";
import { KV } from "@/components/prediction/KeyValue";
import { InstrumentPicker } from "@/components/prediction/InstrumentPicker";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { AnalyzeResponse } from "@/lib/api-types";

const HORIZONS = ["15m", "1h", "4h", "1d", "1w"] as const;
type Horizon = (typeof HORIZONS)[number];
type Lv = { price: number; touches: number };

/** "UPTREND" → "Uptrend", "HIGH_VOL" → "High vol". */
function word(v: unknown): string | undefined {
  if (typeof v !== "string" || !v) return undefined;
  const t = v.replaceAll("_", " ").toLowerCase();
  return t.charAt(0).toUpperCase() + t.slice(1);
}

/** Alignment score in [-1, 1] → plain description. */
function alignment(v: unknown): string | undefined {
  if (typeof v !== "number") return undefined;
  const a = Math.abs(v);
  const dir = v > 0 ? "up" : "down";
  if (a >= 0.6) return `Strongly ${dir}`;
  if (a >= 0.25) return `Mostly ${dir}`;
  return "Mixed";
}

export default function ForexPage() {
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
    for (const s of (dm.support_levels as Lv[] | undefined) ?? []) out.push({ price: s.price, label: `Support ×${s.touches}`, kind: "support" });
    for (const r of (dm.resistance_levels as Lv[] | undefined) ?? []) out.push({ price: r.price, label: `Resistance ×${r.touches}`, kind: "resistance" });
    const er = res.evidence_pack.domain_metrics.expected_range as Record<string, number> | null | undefined;
    if (er) {
      out.push({ price: er.upper_1sigma, label: "Likely high", kind: "band1" }, { price: er.lower_1sigma, label: "Likely low", kind: "band1" });
      out.push({ price: er.upper_2sigma, label: "Outer high", kind: "band2" }, { price: er.lower_2sigma, label: "Outer low", kind: "band2" });
    }
    if (typeof dm.invalidation_level === "number") out.push({ price: dm.invalidation_level, label: "Forecast wrong beyond", kind: "invalidation" });
    return out;
  }, [res]);

  return (
    <>
      <PageHeader
        title="Forex Intelligence"
        description="The chances that a currency pair moves up, down or sideways over your chosen time frame, with the price range it will most likely stay in."
      />
      <Card className="mb-4 flex flex-wrap items-center gap-3 p-3">
        <InstrumentPicker domain="FOREX" value={symbol} onChange={setSymbol} placeholder="Search currency pairs (e.g. EUR, JPY)" />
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
                subtitle="Support and resistance levels, the likely price range, and where the forecast would be proven wrong"
                right={<FreshnessBadge status={res.evidence_pack.freshness} timestamp={res.evidence_pack.as_of_timestamp} />}
              />
              <div className="p-2">
                {res.chart ? <CandlestickChart bars={res.chart.bars} levels={levels} /> : <p className="p-6 text-sm text-muted">No price data available.</p>}
              </div>
            </Card>
            <Card>
              <CardHeader title="Key numbers" subtitle="Measured from recent prices" />
              <div className="p-4">
                <KV rows={[
                  ["Last price", (dm.last_close as number | undefined)?.toFixed(5)],
                  ["Typical move per candle", (dm.atr14 as number | undefined)?.toFixed(5)],
                  ["Move that counts as up or down", (dm.target_threshold as number | undefined)?.toFixed(5)],
                  ["Pivot level", (dm.pivot as number | undefined)?.toFixed(5)],
                  ["Volatility", word(dm.volatility_regime)],
                  ["Trend", word(dm.market_structure)],
                  ["Time frames agreeing", alignment(dm.mtf_alignment_score)],
                  ["Momentum (RSI, 0–100)", (dm.rsi14 as number | undefined)?.toFixed(0)],
                  ["Trend strength (ADX)", (dm.adx14 as number | undefined)?.toFixed(0)],
                  ["Forecast wrong beyond", (dm.invalidation_level as number | undefined)?.toFixed(5)],
                  ["Possible gain vs loss", (dm.implied_rr_ratio as number | undefined) != null ? `${(dm.implied_rr_ratio as number).toFixed(1)} : 1` : undefined],
                  ["Typical trading cost (spread)", (dm.estimated_spread as number | undefined)?.toFixed(5)],
                ]} />
              </div>
            </Card>
          </div>
          {res.evidence_pack.upcoming_catalysts.length > 0 && (
            <Card>
              <CardHeader title="Upcoming news" subtitle="Major economic releases for either currency that can move the price" />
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
