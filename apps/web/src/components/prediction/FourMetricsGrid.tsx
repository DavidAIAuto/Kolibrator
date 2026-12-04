import { Info } from "lucide-react";
import type { ReactNode } from "react";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import {
  CONVICTION,
  dataQualityWord,
  num,
  OUTCOME_LABEL,
  OUTCOME_TEXT,
  pct,
  type PredictionView,
} from "@/lib/prediction-view";
import { cn } from "@/lib/utils";
import { ProbabilityBar } from "./ProbabilityBar";

function Tile({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-border bg-canvas/60 p-4">
      <p className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted" title={hint}>
        {title}
        <Info className="h-3 w-3 opacity-60" aria-label={hint} />
      </p>
      <div className="mt-3">{children}</div>
    </div>
  );
}

function Meter({ value, max = 1, tone }: { value: number; max?: number; tone: string }) {
  return (
    <div className="h-1.5 w-full overflow-hidden rounded bg-border">
      <div className={cn("h-full rounded", tone)} style={{ width: `${Math.max(0, Math.min(1, value / max)) * 100}%` }} />
    </div>
  );
}

const CONF_TONE = { LOW: "bg-bear", MODERATE: "bg-warn", HIGH: "bg-bull" } as const;

/** Four separate answers, never merged into one "confidence" number: what is likely,
 *  how clear-cut the model is, how good its inputs are, and how it has done before. */
export function FourMetricsGrid({ view }: { view: PredictionView }) {
  const h = view.historical;
  const dqTone = view.dataQuality >= 0.85 ? "bg-bull" : view.dataQuality >= 0.65 ? "bg-warn" : "bg-bear";
  const top = view.probabilities[view.predictedOutcome];
  const outcome = OUTCOME_LABEL[view.predictedOutcome] ?? view.predictedOutcome;
  const calibrated = h.ece != null && h.ece < 0.05;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          {view.abstained ? (
            <span className="text-lg font-semibold text-warn">No forecast issued</span>
          ) : (
            <>
              <span className="text-muted">Leans </span>
              <span className={cn("text-lg font-semibold", OUTCOME_TEXT[view.predictedOutcome] ?? "text-fg")}>{outcome}</span>
              {top != null && <span className="num ml-1.5 text-lg font-semibold">{pct(top, 0)}</span>}
              <span className="ml-2 text-muted">· {CONVICTION[view.confidenceLabel]}</span>
            </>
          )}
        </p>
        <FreshnessBadge status={view.freshness} timestamp={view.asOf} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Tile title="Chances" hint="How likely each outcome is, according to the model. Adds up to 100%.">
          {view.abstained && !Object.keys(view.probabilities).length ? (
            <p className="text-sm text-muted">Not available</p>
          ) : (
            <ProbabilityBar probabilities={view.probabilities} highlight={view.predictedOutcome} />
          )}
        </Tile>
        <Tile title="Confidence" hint="How clear-cut the model's view is: do its sub-models agree, and is one outcome well ahead? This is not a probability.">
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-semibold capitalize">{view.confidenceLabel.toLowerCase()}</span>
            <span className="num whitespace-nowrap text-xs text-muted">{view.confidenceScore.toFixed(0)} / 100</span>
          </div>
          <div className="mt-2"><Meter value={view.confidenceScore} max={100} tone={CONF_TONE[view.confidenceLabel]} /></div>
        </Tile>
        <Tile title="Data quality" hint="How fresh and complete the model's inputs are. Under 65% the engine declines to forecast.">
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-semibold">{dataQualityWord(view.dataQuality)}</span>
            <span className="num whitespace-nowrap text-xs text-muted">{pct(view.dataQuality, 0)}</span>
          </div>
          <div className="mt-2"><Meter value={view.dataQuality} tone={dqTone} /></div>
        </Tile>
        <Tile
          title="Track record"
          hint={`Out-of-sample test of this model version. Brier ${num(h.brier_score, 3)} · log loss ${num(h.log_loss, 3)} · calibration error ${num(h.ece, 3)}`}
        >
          {h.sample_size > 0 ? (
            <>
              <p className="text-sm">
                Right on <span className="num font-semibold">{pct(h.directional_accuracy, 0)}</span> of{" "}
                <span className="num font-semibold">{h.sample_size.toLocaleString()}</span> past forecasts
              </p>
              <p className={cn("mt-1 text-xs", calibrated ? "text-bull" : "text-muted")}>
                {calibrated ? "Well calibrated: its percentages have matched reality" : "Calibration still being measured"}
              </p>
            </>
          ) : (
            <p className="text-sm text-muted">No tested model yet</p>
          )}
          <p className="mt-2 truncate text-[10px] text-muted/70" title={h.model_version}>{h.model_version}</p>
        </Tile>
      </div>
    </div>
  );
}
