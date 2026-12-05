"use client";

import { CheckCircle2, Clock, Loader2, XCircle } from "lucide-react";
import { type ReactNode, useMemo } from "react";
import { AIChatDrawer } from "@/components/ai/AIChatDrawer";
import { CandlestickChart, type PriceLevel, type TimeMarker } from "@/components/charts/CandlestickChart";
import { Card } from "@/components/ui/card";
import type { ReplayResponse } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_LABEL, OUTCOME_TEXT, pct, toView } from "@/lib/prediction-view";
import { cn, fmtTime } from "@/lib/utils";
import { useAuth } from "@/stores/auth";
import { AbstentionBanner } from "./AbstentionBanner";
import { EvidenceSections } from "./EvidenceSections";
import { ExplanationCard } from "./ExplanationCard";
import { FourMetricsGrid } from "./FourMetricsGrid";

function KeyValue({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="rounded-md border border-border bg-canvas px-3 py-2">
      <div className="text-[11px] uppercase tracking-wider text-muted">{label}</div>
      <div className="num mt-0.5 text-sm font-medium">{value}</div>
    </div>
  );
}

function useWhen() {
  const tz = useAuth((s) => s.user?.timezone);
  return (iso: string) => fmtTime(iso, tz);
}

function OutcomeCard({ r }: { r: ReplayResponse }) {
  const when = useWhen();
  const p = r.prediction;
  const e = r.evaluation;
  const forecastP = p.probabilities[p.predicted_outcome];
  if (p.abstained) {
    return (
      <Card className="p-4 text-sm text-muted">
        No forecast was issued here, so there is nothing to grade. Holding back is part of an honest track record.
      </Card>
    );
  }
  if (!e) {
    const due = new Date(p.expires_at) > new Date();
    return (
      <Card className="flex items-center gap-3 p-4 text-sm">
        <Clock className="h-4 w-4 shrink-0 text-muted" />
        <span>
          {due
            ? `Waiting for the outcome. This forecast settles ${when(p.expires_at)}.`
            : "Settled, waiting to be graded. Grading runs every 15 minutes once the closing price or final score is in."}
        </span>
      </Card>
    );
  }
  const right = e.is_directional_correct;
  const actualP = p.probabilities[e.actual_outcome];
  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center gap-2">
        {right ? <CheckCircle2 className="h-5 w-5 text-bull" /> : <XCircle className="h-5 w-5 text-bear" />}
        <h3 className="font-semibold">{right ? "The forecast was right" : "The forecast was wrong"}</h3>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <KeyValue label="Forecast" value={<span className={OUTCOME_TEXT[p.predicted_outcome]}>{OUTCOME_LABEL[p.predicted_outcome] ?? p.predicted_outcome} ({pct(forecastP)})</span>} />
        <KeyValue label="What happened" value={<span className={OUTCOME_TEXT[e.actual_outcome]}>{OUTCOME_LABEL[e.actual_outcome] ?? e.actual_outcome}</span>} />
        <KeyValue label="Chance it gave that outcome" value={pct(actualP)} />
        {p.domain === "SPORTS" && r.fixture ? (
          <KeyValue label="Final score" value={`${r.fixture.home} ${r.fixture.home_score_ft ?? "?"}–${r.fixture.away_score_ft ?? "?"} ${r.fixture.away}`} />
        ) : (
          <KeyValue label="Price move" value={e.actual_numeric_value == null ? "—" : `${e.actual_numeric_value >= 0 ? "+" : ""}${e.actual_numeric_value.toFixed(3)}%`} />
        )}
      </div>
      <p className="mt-3 text-xs text-muted">
        Accuracy score {e.brier_score?.toFixed(3) ?? "—"} (0 is perfect, 2 is the worst possible; lower is better). Graded {when(e.evaluated_at)}.
      </p>
    </Card>
  );
}

export function ReplayView({ id }: { id: string }) {
  const when = useWhen();
  const { data: r, loading, error } = useApi<ReplayResponse>(`/api/v1/predictions/${id}/replay`);

  const markers = useMemo<TimeMarker[]>(
    () =>
      r
        ? [
            { time: Math.floor(new Date(r.issued_at).getTime() / 1000), label: "Issued", color: "#8B93A7" },
            { time: Math.floor(new Date(r.prediction.expires_at).getTime() / 1000), label: "Settles", color: "#F97316" },
          ]
        : [],
    [r],
  );
  const levels = useMemo<PriceLevel[]>(() => {
    const rg = r?.prediction.expected_range;
    if (!rg) return [];
    const out: PriceLevel[] = [];
    if (rg.lower_1sigma != null) out.push({ price: rg.lower_1sigma, label: "Expected low", kind: "band1" });
    if (rg.upper_1sigma != null) out.push({ price: rg.upper_1sigma, label: "Expected high", kind: "band1" });
    return out;
  }, [r]);

  if (loading) return <Loader2 className="h-5 w-5 animate-spin text-muted" />;
  if (error) return <p className="text-sm text-bear">{error}</p>;
  if (!r) return null;
  const p = r.prediction;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        <span>Issued {when(r.issued_at)}</span>
        <span>·</span>
        <span>Shown exactly as it was issued. Nothing has been recalculated.</span>
        <div className="flex-1" />
        <AIChatDrawer predictionId={p.id} />
      </div>
      <OutcomeCard r={r} />
      {r.chart && r.chart.bars.length > 0 && (
        <Card className={cn("p-3")}>
          <CandlestickChart bars={r.chart.bars} levels={levels} markers={markers} height={320} />
        </Card>
      )}
      {p.abstained && <AbstentionBanner reason={p.abstention_reason ?? null} />}
      <Card className="p-4">
        <FourMetricsGrid view={toView(p.evidence_pack, p.predicted_outcome, p.expires_at, p)} />
      </Card>
      <EvidenceSections pack={p.evidence_pack} />
      <ExplanationCard predictionId={p.id} initial={p.ai_explanation} />
    </div>
  );
}
