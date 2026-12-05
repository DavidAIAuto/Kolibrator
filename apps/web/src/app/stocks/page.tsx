"use client";

import { AlertTriangle, Loader2, Play } from "lucide-react";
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
import { pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

const HORIZONS = ["1d", "1w", "1m"] as const;
type Horizon = (typeof HORIZONS)[number];

const PILLAR_LABEL: Record<string, string> = {
  growth: "Growth",
  profitability: "Profitability",
  valuation: "Value for money",
  financial_health: "Financial health",
  balance_sheet: "Financial health",
  cash_flow: "Cash generation",
  dividends: "Dividends",
  momentum: "Momentum",
};

function Pillar({ name, score }: { name: string; score: number | null }) {
  return (
    <div>
      <div className="flex justify-between text-xs"><span className="text-muted">{PILLAR_LABEL[name] ?? name.replaceAll("_", " ")}</span><span className="num">{score == null ? "—" : score.toFixed(0)}</span></div>
      <div className="mt-1 h-1.5 overflow-hidden rounded bg-border">
        {score != null && <div className={cn("h-full", score >= 60 ? "bg-bull" : score <= 40 ? "bg-bear" : "bg-warn")} style={{ width: `${score}%` }} />}
      </div>
    </div>
  );
}

export default function StocksPage() {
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
      { price: er.upper_1sigma, label: "Likely high", kind: "band1" }, { price: er.lower_1sigma, label: "Likely low", kind: "band1" },
      { price: er.upper_2sigma, label: "Outer high", kind: "band2" }, { price: er.lower_2sigma, label: "Outer low", kind: "band2" },
    ];
  }, [res]);
  const fm = dm.fundamental_metrics ?? {};
  const t = dm.technicals ?? {};

  return (
    <>
      <PageHeader title="Stock Intelligence" description="The chance that a stock or ETF closes higher or lower over your chosen time frame, combining recent price behaviour with the company's financial results." />
      <Card className="mb-4 flex flex-wrap items-center gap-3 p-3">
        <InstrumentPicker domain="STOCK" value={symbol} onChange={setSymbol} placeholder="Search stocks & ETFs (ticker or name)" />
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
              <AlertTriangle className="h-4 w-4 shrink-0" /> The company reports earnings on {dm.next_earnings_date}, before this forecast ends. Results can move the price sharply, so the likely range is wider and confidence is kept at moderate or lower.
            </div>
          )}
          <div className="grid gap-4 xl:grid-cols-3">
            <Card className="xl:col-span-2">
              <CardHeader title={`${symbol} · daily`} subtitle={`Likely price range over the next ${horizon}`} right={<FreshnessBadge status={res.evidence_pack.freshness} timestamp={res.evidence_pack.as_of_timestamp} />} />
              <div className="p-2">{res.chart ? <CandlestickChart bars={res.chart.bars} levels={levels} /> : <p className="p-6 text-sm text-muted">No price data available.</p>}</div>
            </Card>
            <Card>
              <CardHeader title="Price trend vs company results" subtitle={`Company results count for ${pct(dm.fundamental_weight ?? 0, 0)} of this forecast`} />
              <div className="space-y-4 p-4">
                <div className="grid grid-cols-2 gap-3 text-center">
                  <div className="rounded border border-border p-2"><p className="text-[10px] uppercase text-muted">Price trend</p><p className={cn("text-sm font-semibold", res.evidence_pack.abstained ? "text-muted" : dm.technical_bias === "BULLISH" ? "text-bull" : dm.technical_bias === "BEARISH" ? "text-bear" : "text-muted")}>{res.evidence_pack.abstained ? "—" : dm.technical_bias === "BULLISH" ? "Positive" : dm.technical_bias === "BEARISH" ? "Negative" : "—"}</p></div>
                  <div className="rounded border border-border p-2"><p className="text-[10px] uppercase text-muted">Company results score</p><p className="num text-sm font-semibold">{dm.fundamental_score != null ? `${Math.round(dm.fundamental_score)} / 100` : "Not available"}</p></div>
                </div>
                {Object.entries((dm.fundamental_pillars ?? {}) as Record<string, number | null>).map(([k, v]) => <Pillar key={k} name={k} score={v} />)}
                <p className="text-[10px] text-muted/70">Each score ranks the company against others in its sector (100 = best), using only reports that were already published.</p>
              </div>
            </Card>
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Card>
              <CardHeader title="Company results" subtitle={fm.latest_filing_date ? `From the report published ${fm.latest_filing_date}` : "No published reports available"} />
              <div className="p-4"><KV rows={[
                ["Sales growth (1 year)", pct(fm.revenue_yoy)], ["Earnings per share growth (1 year)", pct(fm.eps_yoy)], ["Operating margin", pct(fm.operating_margin)],
                ["Free cash flow yield", pct(fm.fcf_yield, 2)], ["Debt vs yearly earnings", fm.net_debt_to_ebitda != null ? `${fm.net_debt_to_ebitda.toFixed(1)}×` : undefined],
                ["Price / earnings (P/E)", fm.trailing_pe?.toFixed(1) ?? "Not meaningful (no profit)"], ["Dividend yield", pct(fm.dividend_yield, 2)],
              ]} /></div>
            </Card>
            <Card>
              <CardHeader title="Recent price behaviour" subtitle="As of the last full trading day" />
              <div className="p-4"><KV rows={[
                ["Change over 1 week", pct(t.ret_5d)], ["Change over 1 month", pct(t.ret_20d)], ["Vs the S&P 500 (1 month)", pct(t.rs_vs_spy_20d)],
                ["Trading volume vs usual", t.volume_ratio != null ? `${t.volume_ratio.toFixed(1)}×` : undefined], ["Momentum (RSI, 0–100)", t.rsi14?.toFixed(0)], ["Typical daily move", pct(t.atr_pct, 2)],
                ["Sensitivity to the market (beta)", t.beta_60d?.toFixed(2)], ["Distance from 1-year high", pct(t.dist_52w_high)],
              ]} /></div>
            </Card>
          </div>
        </AnalysisResult>
      )}
    </>
  );
}
