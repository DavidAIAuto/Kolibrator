"use client";

import { CheckCircle2, Clock, RefreshCw, X, XCircle } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { ReplayView } from "@/components/prediction/ReplayView";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { PredictionListItem } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_LABEL, OUTCOME_TEXT, pct } from "@/lib/prediction-view";
import { cn, fmtTime, isUuid } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

const DOMAINS = ["ALL", "FOREX", "STOCK", "SPORTS"] as const;
const STATUS = ["ALL", "RIGHT", "WRONG", "WAITING"] as const;
const STATUS_QUERY: Record<(typeof STATUS)[number], string> = {
  ALL: "",
  RIGHT: "&graded=true&correct=true",
  WRONG: "&graded=true&correct=false",
  WAITING: "&graded=false",
};

function Result({ p }: { p: PredictionListItem }) {
  if (p.abstained) return <span className="text-muted">No forecast</span>;
  if (p.is_correct == null) {
    return (
      <span className="flex items-center gap-1 text-muted">
        <Clock className="h-3.5 w-3.5" /> {new Date(p.expires_at) > new Date() ? "Open" : "Grading"}
      </span>
    );
  }
  return p.is_correct ? (
    <span className="flex items-center gap-1 text-bull"><CheckCircle2 className="h-3.5 w-3.5" /> Right</span>
  ) : (
    <span className="flex items-center gap-1 text-bear"><XCircle className="h-3.5 w-3.5" /> Wrong</span>
  );
}

function History() {
  const tz = useAuth((s) => s.user?.timezone);
  const [domain, setDomain] = useState<(typeof DOMAINS)[number]>("ALL");
  const [status, setStatus] = useState<(typeof STATUS)[number]>("ALL");
  const [open, setOpen] = useState<PredictionListItem | null>(null);
  // Alerts link here as /history?prediction=<id>.
  const router = useRouter();
  const rawLinked = useSearchParams().get("prediction");
  const linked = isUuid(rawLinked) ? rawLinked : null;
  const closeLinked = () => router.replace("/history", { scroll: false });
  const q = `${domain === "ALL" ? "" : `&domain=${domain}`}${STATUS_QUERY[status]}`;
  const { data, loading, error, reload } = useApi<PredictionListItem[]>(`/api/v1/predictions?limit=200${q}`);

  return (
    <>
      <PageHeader
        title="Historical Analysis"
        description="Every past forecast exactly as it was issued, next to what actually happened. Score: 0 is perfect, lower is better."
        right={<Button variant="outline" size="sm" onClick={reload}><RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh</Button>}
      />
      <div className="mb-4 flex flex-wrap gap-3">
        <Segmented options={DOMAINS} value={domain} onChange={setDomain} />
        <Segmented options={STATUS} value={status} onChange={setStatus} />
      </div>
      <Card className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-[11px] uppercase tracking-wider text-muted">
            <tr className="border-b border-border">
              {["Issued", "Asset", "Time frame", "Forecast", "Chance", "What happened", "Result", "Score"].map((h) => (
                <th key={h} className="whitespace-nowrap px-4 py-2 text-left font-medium">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody className="num">
            {error && <tr><td colSpan={8} className="px-4 py-6 text-bear">{error}</td></tr>}
            {data?.length === 0 && (
              <tr><td colSpan={8} className="px-4 py-6 text-muted">Nothing here yet. Forecasts appear once you run an analysis, and are graded after they settle.</td></tr>
            )}
            {data?.map((p) => (
              <tr key={p.id} onClick={() => setOpen(p)} className="cursor-pointer border-b border-border/60 hover:bg-surface-hover">
                <td className="whitespace-nowrap px-4 py-2 text-muted">{fmtTime(p.created_at, tz)}</td>
                <td className="px-4 py-2 font-sans">{p.asset_label}</td>
                <td className="px-4 py-2">{p.horizon}</td>
                <td className={cn("px-4 py-2 font-semibold", OUTCOME_TEXT[p.predicted_outcome])}>{OUTCOME_LABEL[p.predicted_outcome] ?? p.predicted_outcome}</td>
                <td className="px-4 py-2">{pct(p.top_probability)}</td>
                <td className={cn("px-4 py-2", p.actual_outcome && OUTCOME_TEXT[p.actual_outcome])}>
                  {p.actual_outcome ? OUTCOME_LABEL[p.actual_outcome] ?? p.actual_outcome : "—"}
                </td>
                <td className="px-4 py-2 font-sans"><Result p={p} /></td>
                <td className="px-4 py-2">{p.brier_score == null ? "—" : p.brier_score.toFixed(3)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      {open && (
        <div className="fixed inset-0 z-40 flex justify-end bg-black/60" onClick={() => setOpen(null)}>
          <aside className="h-full w-full max-w-4xl overflow-y-auto border-l border-border bg-canvas p-5" onClick={(e) => e.stopPropagation()}>
            <div className="mb-4 flex items-center justify-between gap-3">
              <div>
                <h2 className="text-lg font-semibold">{open.asset_label}</h2>
                <p className="text-xs text-muted">{open.domain} · {open.horizon}</p>
              </div>
              <Button variant="ghost" size="icon" onClick={() => setOpen(null)} aria-label="Close"><X className="h-4 w-4" /></Button>
            </div>
            <ReplayView id={open.id} />
          </aside>
        </div>
      )}
      {linked && !open && (
        <div className="fixed inset-0 z-40 flex justify-end bg-black/60" onClick={closeLinked}>
          <aside className="h-full w-full max-w-4xl overflow-y-auto border-l border-border bg-canvas p-5" onClick={(e) => e.stopPropagation()}>
            <div className="mb-4 flex items-center justify-between gap-3">
              <h2 className="text-lg font-semibold">Forecast</h2>
              <Button variant="ghost" size="icon" onClick={closeLinked} aria-label="Close"><X className="h-4 w-4" /></Button>
            </div>
            <ReplayView id={linked} />
          </aside>
        </div>
      )}
    </>
  );
}

export default function HistoryPage() {
  return (
    <Suspense>
      <History />
    </Suspense>
  );
}
