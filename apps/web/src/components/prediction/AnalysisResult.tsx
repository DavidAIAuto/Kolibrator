"use client";

import { Clock, Database, Scale, Wallet } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";
import { AIChatDrawer } from "@/components/ai/AIChatDrawer";
import { Card } from "@/components/ui/card";
import type { AnalyzeResponse } from "@/lib/api-types";
import { toView } from "@/lib/prediction-view";
import { AbstentionBanner } from "./AbstentionBanner";
import { EvidenceSections } from "./EvidenceSections";
import { ExplanationCard } from "./ExplanationCard";
import { FourMetricsGrid } from "./FourMetricsGrid";

/** Link that opens the paper-trading ticket pre-filled from this forecast. */
function paperHref(res: AnalyzeResponse): { href: string; label: string } | null {
  const pid = res.prediction?.id;
  const pack = res.evidence_pack;
  if (!pid || pack.abstained) return null;
  if (pack.domain === "SPORTS") return { href: `/paper-trading?bet=${pid}`, label: "Paper bet" };
  const side = res.predicted_outcome === "UP" ? "BUY" : res.predicted_outcome === "DOWN" ? "SELL" : null;
  const dm = pack.domain_metrics as Record<string, unknown>;
  const symbol = typeof dm.symbol === "string" ? dm.symbol : pack.asset_label;
  if (!side) return null;
  const q = new URLSearchParams({ domain: pack.domain, symbol, side, prediction: pid });
  if (typeof dm.invalidation_level === "number") q.set("sl", String(dm.invalidation_level));
  const rg = res.prediction?.expected_range;
  const tp = side === "BUY" ? rg?.upper_1sigma : rg?.lower_1sigma;
  if (typeof tp === "number") q.set("tp", String(tp));
  return { href: `/paper-trading?${q.toString()}`, label: "Paper trade this" };
}

export function AnalysisResult({ res, children }: { res: AnalyzeResponse; children?: ReactNode }) {
  const view = toView(res.evidence_pack, res.predicted_outcome, res.expires_at, res.prediction);
  const pid = res.prediction?.id;
  const paper = paperHref(res);
  return (
    <div className="space-y-4">
      {view.abstained && <AbstentionBanner reason={view.abstentionReason} />}
      {(res.evidence_pack.domain_metrics as Record<string, unknown>).forecast_source === "bookmaker_consensus" && (
        <div role="note" className="flex gap-3 rounded-lg border border-border bg-surface p-3 text-sm">
          <Scale className="mt-0.5 h-4 w-4 shrink-0 text-muted" />
          <p>
            <span className="font-semibold">Based on the bookmakers&apos; consensus.</span>{" "}
            <span className="text-muted">
              The model has no rating for one or both teams in this competition yet, so these chances mirror the betting market
              and carry no independent edge.
            </span>
          </p>
        </div>
      )}
      <Card className="p-4">
        <FourMetricsGrid view={view} />
        <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-border pt-3 text-xs text-muted">
          <span className="flex items-center gap-1"><Clock className="h-3.5 w-3.5" /> Settles {new Date(res.expires_at).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</span>
          <span className="flex items-center gap-1">
            <Database className="h-3.5 w-3.5" />
            {res.persisted ? "Saved to your prediction history" : "Not saved (no tested model for this market yet)"}
          </span>
          <div className="flex-1" />
          {paper && (
            <Link href={paper.href} className="flex items-center gap-1 rounded-md border border-border px-2.5 py-1 text-xs text-fg hover:bg-surface-hover">
              <Wallet className="h-3.5 w-3.5" /> {paper.label}
            </Link>
          )}
          {pid && <AIChatDrawer predictionId={pid} />}
        </div>
      </Card>
      {children}
      <EvidenceSections pack={res.evidence_pack} />
      {pid && <ExplanationCard predictionId={pid} initial={res.prediction?.ai_explanation} />}
    </div>
  );
}
