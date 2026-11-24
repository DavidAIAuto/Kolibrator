"use client";

import { AlertTriangle, Loader2, Play } from "lucide-react";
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
import { pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

const HORIZONS = ["1d", "1w", "1m"] as const;
type Horizon = (typeof HORIZONS)[number];

function Pillar({ name, score }: { name: string; score: number | null }) {
  return (
    <div>
      <div className="flex justify-between text-xs"><span className="capitalize text-muted">{name.replace("_", " ")}</span><span className="num">{score == null ? "n/a" : score.toFixed(0)}</span></div>
      <div className="mt-1 h-1.5 overflow-hidden rounded bg-border">
        {score != null && <div className={cn("h-full", score >= 60 ? "bg-bull" : score <= 40 ? "bg-bear" : "bg-warn")} style={{ width: `${score}%` }} />}
      </div>
    </div>
  );
}

export default function StocksPage() {
  const { data: stocks } = useApi<InstrumentOut[]>("/api/v1/instruments?domain=STOCK");
  const [symbol, setSymbol] = useState("AAPL");
  const [horizon, setHorizon] = useState<Horizon>("1w");
  const [res, setRes] = useState<AnalyzeResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function analyze() {
    setBusy(true);
    setErr(null);
    try {
      setRes(await apiJson<AnalyzeResponse>("/api/v1/engines/stocks/analyze", { method: "POST", body: JSON.stringify({ symbol, horizon }) }));
    } catch (e) {
      setErr(e instanceof ApiError ? e.detail : "Analysis failed");
    } finally {
      setBusy(false);
    }
  }

  const dm = (res?.evidence_pack.domain_metrics ?? {}) as Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
  const levels = useMemo<PriceLevel[]>(() => {
    const er = res?.evidence_pack.domain_metrics.expected_range as Record<string, number> | null | undefined;
    if (!er) return [];
    return [
      { price: er.upper_1sigma, label: "+1σ", kind: "band1" }, { price: er.lower_1sigma, label: "−1σ", kind: "band1" },
      { price: er.upper_2sigma, label: "+2σ", kind: "band2" }, { price: er.lower_2sigma, label: "−2σ", kind: "band2" },
    ];
  }, [res]);
  const fm = dm.fundamental_metrics ?? {};
  const t = dm.technicals ?? {};

  return (
    <>
      <PageHeader title="Stock Intelligence" description="Dual-track: technical model (1d/1w primary) blended with point-in-time fundamentals (1m primary)." />
      <Card className="mb-4 flex flex-wrap items-center gap-3 p-3">
        <select value={symbol} onChange={(e) => setSymbol(e.target.value)} className="num h-9 rounded-md border border-border bg-canvas px-2 text-sm" aria-label="Symbol">
          {(stocks ?? []).filter((s) => s.asset_class_tier === "US_EQUITY").map((s) => (
            <option key={s.symbol} value={s.symbol}>{s.symbol} · {s.display_name}</option>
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
          {dm.binary_earnings_risk && (
            <div className="flex gap-2 rounded-lg border border-warn/40 bg-warn/10 p-3 text-sm text-warn">
              <AlertTriangle className="h-4 w-4 shrink-0" /> Earnings on {dm.next_earnings_date} fall inside the horizon: range widened, confidence capped at MODERATE.
            </div>
          )}
          <div className="grid gap-4 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader title={`${symbol} · daily`} subtitle={`Expected range over ${horizon}`} right={<FreshnessBadge status={res.evidence_pack.freshness} timestamp={res.evidence_pack.as_of_timestamp} />} />
              <div className="p-2">{res.chart ? <CandlestickChart bars={res.chart.bars} levels={levels} /> : <p className="p-6 text-sm text-muted">No price data available.</p>}</div>
            </Card>
            <Card>
              <CardHeader title="Technical vs fundamental" subtitle={`Fundamental weight ${pct(dm.fundamental_weight ?? 0, 0)}`} />
              <div className="space-y-4 p-4">
                <div className="grid grid-cols-2 gap-3 text-center">
                  <div className="rounded border border-border p-2"><p className="text-[10px] uppercase text-muted">Technical bias</p><p className={cn("text-sm font-semibold", dm.technical_bias === "BULLISH" ? "text-bull" : dm.technical_bias === "BEARISH" ? "text-bear" : "text-muted")}>{dm.technical_bias ?? "—"}</p></div>
                  <div className="rounded border border-border p-2"><p className="text-[10px] uppercase text-muted">Fundamental score</p><p className="num text-sm font-semibold">{dm.fundamental_score ?? "n/a"}</p></div>
                </div>
                {Object.entries((dm.fundamental_pillars ?? {}) as Record<string, number | null>).map(([k, v]) => <Pillar key={k} name={k} score={v} />)}
                <p className="text-[10px] text-muted/70">Pillars are peer percentiles from filings available on or before today (filing_date ≤ as_of).</p>
              </div>
            </Card>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader title="Fundamentals (point-in-time)" subtitle={fm.latest_filing_date ? `Latest filing ${fm.latest_filing_date}` : "No filings available"} />
              <div className="p-4"><KV rows={[
                ["Revenue YoY", pct(fm.revenue_yoy)], ["EPS YoY", pct(fm.eps_yoy)], ["Operating margin", pct(fm.operating_margin)],
                ["FCF yield", pct(fm.fcf_yield, 2)], ["Net debt / EBITDA", fm.net_debt_to_ebitda?.toFixed(2)],
                ["Trailing P/E", fm.trailing_pe?.toFixed(1) ?? "n/a (EPS ≤ 0 or missing)"], ["Dividend yield", pct(fm.dividend_yield, 2)],
              ]} /></div>
            </Card>
            <Card>
              <CardHeader title="Technicals" subtitle="Latest completed session" />
              <div className="p-4"><KV rows={[
                ["Return 5d", pct(t.ret_5d)], ["Return 20d", pct(t.ret_20d)], ["RS vs SPY (20d)", pct(t.rs_vs_spy_20d)],
                ["Volume ratio", t.volume_ratio?.toFixed(2)], ["RSI(14)", t.rsi14?.toFixed(1)], ["ATR %", pct(t.atr_pct, 2)],
                ["Beta (60d)", t.beta_60d?.toFixed(2)], ["Vs 52w high", pct(t.dist_52w_high)],
              ]} /></div>
            </Card>
          </div>
        </AnalysisResult>
      )}
    </>
  );
}
