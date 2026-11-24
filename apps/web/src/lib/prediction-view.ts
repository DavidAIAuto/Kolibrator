/** Normalises an evidence pack (+ optional persisted prediction) into the four
 *  orthogonal metrics the UI must always show separately (spec §1.3). */
import type { EvidencePack, FreshnessStatus, HistoricalAccuracyRef, PredictionResponse } from "./api-types";

export type ConfidenceLabel = "LOW" | "MODERATE" | "HIGH";

export interface PredictionView {
  id: string | null;
  assetLabel: string;
  domain: string;
  horizon: string;
  predictedOutcome: string;
  probabilities: Record<string, number>;
  confidenceScore: number;
  confidenceLabel: ConfidenceLabel;
  dataQuality: number;
  historical: HistoricalAccuracyRef;
  freshness: FreshnessStatus;
  asOf: string;
  expiresAt: string;
  abstained: boolean;
  abstentionReason: string | null;
  pack: EvidencePack;
}

export function toView(pack: EvidencePack, predictedOutcome: string, expiresAt: string, p?: PredictionResponse | null): PredictionView {
  const dm = pack.domain_metrics as Record<string, unknown>;
  const hist = (p?.historical_accuracy ?? dm.historical_accuracy ?? { model_version: "none", sample_size: 0 }) as HistoricalAccuracyRef;
  return {
    id: p?.id ?? null,
    assetLabel: pack.asset_label,
    domain: pack.domain,
    horizon: pack.horizon,
    predictedOutcome,
    probabilities: pack.probabilities,
    confidenceScore: pack.model_confidence_score,
    confidenceLabel: (p?.model_confidence_label ?? dm.model_confidence_label ?? "LOW") as ConfidenceLabel,
    dataQuality: pack.data_quality_score,
    historical: hist,
    freshness: pack.freshness,
    asOf: pack.as_of_timestamp,
    expiresAt,
    abstained: pack.abstained,
    abstentionReason: pack.abstention_reason ?? null,
    pack,
  };
}

export const OUTCOME_COLORS: Record<string, string> = {
  UP: "bg-bull", HOME: "bg-bull", OVER: "bg-bull", YES: "bg-bull",
  DOWN: "bg-bear", AWAY: "bg-bear", UNDER: "bg-bear", NO: "bg-bear",
  RANGE: "bg-slate-500", DRAW: "bg-slate-500",
};

export const OUTCOME_TEXT: Record<string, string> = {
  UP: "text-bull", HOME: "text-bull", DOWN: "text-bear", AWAY: "text-bear",
  RANGE: "text-slate-300", DRAW: "text-slate-300", ABSTAIN: "text-warn",
};

export const pct = (v: number | null | undefined, d = 1) => (v == null || Number.isNaN(v) ? "—" : `${(v * 100).toFixed(d)}%`);
export const num = (v: number | null | undefined, d = 4) => (v == null || Number.isNaN(v) ? "—" : v.toFixed(d));
