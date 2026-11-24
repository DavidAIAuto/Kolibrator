"use client";

import { Loader2, RefreshCw, X } from "lucide-react";
import { useState } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { AIChatDrawer } from "@/components/ai/AIChatDrawer";
import { AbstentionBanner } from "@/components/prediction/AbstentionBanner";
import { EvidenceSections } from "@/components/prediction/EvidenceSections";
import { ExplanationCard } from "@/components/prediction/ExplanationCard";
import { FourMetricsGrid } from "@/components/prediction/FourMetricsGrid";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { PredictionListItem, PredictionResponse } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_TEXT, pct, toView } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

const DOMAINS = ["ALL", "FOREX", "STOCK", "SPORTS"] as const;
const CONF_TONE: Record<string, string> = { LOW: "text-bear", MODERATE: "text-warn", HIGH: "text-bull" };

function Detail({ id, onClose }: { id: string; onClose: () => void }) {
  const { data: p, loading, error } = useApi<PredictionResponse>(`/api/v1/predictions/${id}`);
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/60" onClick={onClose}>
      <aside className="h-full w-full max-w-4xl overflow-y-auto border-l border-border bg-canvas p-5" onClick={(e) => e.stopPropagation()}>
        <div className="mb-4 flex items-center justify-between gap-3">
          <div>
            <h2 className="text-lg font-semibold">{p?.evidence_pack.asset_label ?? "Prediction"}</h2>
            <p className="num text-xs text-muted">{id}</p>
          </div>
          <div className="flex items-center gap-2">
            {p && <AIChatDrawer predictionId={p.id} />}
            <Button variant="ghost" size="icon" onClick={onClose} aria-label="Close"><X className="h-4 w-4" /></Button>
          </div>
        </div>
        {loading && <Loader2 className="h-5 w-5 animate-spin text-muted" />}
        {error && <p className="text-sm text-bear">{error}</p>}
        {p && (
          <div className="space-y-4">
            {p.abstained && <AbstentionBanner reason={p.abstention_reason ?? null} />}
            <Card className="p-4"><FourMetricsGrid view={toView(p.evidence_pack, p.predicted_outcome, p.expires_at, p)} /></Card>
            <EvidenceSections pack={p.evidence_pack} />
            <ExplanationCard predictionId={p.id} initial={p.ai_explanation} />
            <details className="rounded-lg border border-border bg-surface p-4 text-xs">
              <summary className="cursor-pointer text-sm font-medium">Raw evidence pack (immutable audit snapshot)</summary>
              <pre className="num mt-3 max-h-96 overflow-auto whitespace-pre-wrap text-muted">{JSON.stringify(p.evidence_pack, null, 2)}</pre>
            </details>
          </div>
        )}
      </aside>
    </div>
  );
}

export default function PredictionsPage() {
  const [domain, setDomain] = useState<(typeof DOMAINS)[number]>("ALL");
  const [open, setOpen] = useState<string | null>(null);
  const q = domain === "ALL" ? "" : `&domain=${domain}`;
  const { data, loading, error, reload } = useApi<PredictionListItem[]>(`/api/v1/predictions?limit=100${q}`);

  return (
    <>
      <PageHeader
        title="Predictions & Signals"
        description="Every recorded forecast with its four separate metrics. Abstentions are recorded too: declining to forecast is part of the track record."
        right={<Button variant="outline" size="sm" onClick={reload}><RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh</Button>}
      />
      <div className="mb-4"><Segmented options={DOMAINS} value={domain} onChange={setDomain} /></div>
      <Card className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-[11px] uppercase tracking-wider text-muted">
            <tr className="border-b border-border">
              {["Created", "Asset", "Domain", "Horizon", "Outcome", "Top p", "Confidence", "Data quality", "Freshness", "Expires"].map((h) => (
                <th key={h} className="whitespace-nowrap px-4 py-2 text-left font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="num">
            {error && <tr><td colSpan={10} className="px-4 py-6 text-bear">{error}</td></tr>}
            {data?.length === 0 && <tr><td colSpan={10} className="px-4 py-6 text-muted">No predictions yet. Run an analysis on the Forex, Stocks or Sports page.</td></tr>}
            {data?.map((p) => (
              <tr key={p.id} onClick={() => setOpen(p.id)} className="cursor-pointer border-b border-border/60 hover:bg-surface-hover">
                <td className="whitespace-nowrap px-4 py-2 text-muted">{new Date(p.created_at).toLocaleString()}</td>
                <td className="px-4 py-2 font-sans">{p.asset_label}</td>
                <td className="px-4 py-2 text-muted">{p.domain}</td>
                <td className="px-4 py-2">{p.horizon}</td>
                <td className={cn("px-4 py-2 font-semibold", OUTCOME_TEXT[p.predicted_outcome])}>{p.predicted_outcome}</td>
                <td className="px-4 py-2">{pct(p.top_probability)}</td>
                <td className={cn("px-4 py-2", CONF_TONE[p.model_confidence_label])}>{p.model_confidence_score.toFixed(0)} {p.model_confidence_label}</td>
                <td className="px-4 py-2">{p.data_quality_score.toFixed(2)}</td>
                <td className="px-4 py-2 text-muted">{p.freshness}</td>
                <td className="whitespace-nowrap px-4 py-2 text-muted">{new Date(p.expires_at).toLocaleString()}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      {open && <Detail id={open} onClose={() => setOpen(null)} />}
    </>
  );
}
