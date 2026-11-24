"use client";

import { Clock, Database } from "lucide-react";
import type { ReactNode } from "react";
import { AIChatDrawer } from "@/components/ai/AIChatDrawer";
import { Card } from "@/components/ui/card";
import type { AnalyzeResponse } from "@/lib/api-types";
import { toView } from "@/lib/prediction-view";
import { AbstentionBanner } from "./AbstentionBanner";
import { EvidenceSections } from "./EvidenceSections";
import { ExplanationCard } from "./ExplanationCard";
import { FourMetricsGrid } from "./FourMetricsGrid";

export function AnalysisResult({ res, children }: { res: AnalyzeResponse; children?: ReactNode }) {
  const view = toView(res.evidence_pack, res.predicted_outcome, res.expires_at, res.prediction);
  const pid = res.prediction?.id;
  return (
    <div className="space-y-4">
      {view.abstained && <AbstentionBanner reason={view.abstentionReason} />}
      <Card className="p-4">
        <FourMetricsGrid view={view} />
        <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-border pt-3 text-xs text-muted">
          <span className="flex items-center gap-1"><Clock className="h-3.5 w-3.5" /> Resolves {new Date(res.expires_at).toLocaleString()}</span>
          <span className="flex items-center gap-1">
            <Database className="h-3.5 w-3.5" />
            {res.persisted ? `Recorded as ${pid?.slice(0, 8)} for grading` : "Not recorded (no validated model deployed)"}
          </span>
          <div className="flex-1" />
          {pid && <AIChatDrawer predictionId={pid} />}
        </div>
      </Card>
      {children}
      <EvidenceSections pack={res.evidence_pack} />
      {pid && <ExplanationCard predictionId={pid} initial={res.prediction?.ai_explanation} />}
    </div>
  );
}
