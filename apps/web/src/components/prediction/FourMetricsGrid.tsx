import { Info } from "lucide-react";
import type { ReactNode } from "react";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import { num, OUTCOME_TEXT, pct, type PredictionView } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";
import { ProbabilityBar } from "./ProbabilityBar";

function Tile({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return (
    <div className="rounded-lg border border-border bg-canvas/60 p-4">
      <p className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-muted" title={hint}>
        {title}
        <Info className="h-3 w-3 opacity-60" />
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

/** Spec §12.2: four orthogonal metrics, never merged into one "confidence" number. */
export function FourMetricsGrid({ view }: { view: PredictionView }) {
  const h = view.historical;
  const dqTone = view.dataQuality >= 0.85 ? "bg-bull" : view.dataQuality >= 0.65 ? "bg-warn" : "bg-bear";
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-baseline gap-3">
          <span className="text-xs uppercase tracking-wider text-muted">Outcome</span>
          <span className={cn("num text-lg font-semibold", OUTCOME_TEXT[view.predictedOutcome] ?? "text-fg")}>
            {view.predictedOutcome}
          </span>
        </div>
        <FreshnessBadge status={view.freshness} timestamp={view.asOf} />
      </div>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Tile title="Probabilities" hint="Calibrated outcome distribution (sums to 100%)">
          {view.abstained && !Object.keys(view.probabilities).length ? (
            <p className="text-sm text-muted">Withheld (abstained)</p>
          ) : (
            <ProbabilityBar probabilities={view.probabilities} highlight={view.predictedOutcome} />
          )}
        </Tile>
        <Tile title="Model confidence" hint="Ensemble agreement × distribution sharpness − event risk. Not a probability.">
          <div className="flex items-baseline gap-2">
            <span className="num text-2xl font-semibold">{view.confidenceScore.toFixed(0)}</span>
            <span className="text-xs text-muted">/ 100 · {view.confidenceLabel}</span>
          </div>
          <div className="mt-2"><Meter value={view.confidenceScore} max={100} tone={CONF_TONE[view.confidenceLabel]} /></div>
        </Tile>
        <Tile title="Data quality" hint="Feed freshness and completeness of required inputs. Below 0.65 forces abstention.">
          <div className="flex items-baseline gap-2">
            <span className="num text-2xl font-semibold">{view.dataQuality.toFixed(2)}</span>
            <span className="text-xs text-muted">/ 1.00</span>
          </div>
          <div className="mt-2"><Meter value={view.dataQuality} tone={dqTone} /></div>
        </Tile>
        <Tile title="Historical accuracy" hint="Out-of-sample metrics of this model version. Brier uses the multi-class sum form, range 0-2, lower is better.">
          {h.sample_size > 0 ? (
            <dl className="num grid grid-cols-2 gap-x-3 gap-y-1 text-xs">
              <dt className="text-muted">Brier</dt><dd className="text-right">{num(h.brier_score, 3)}</dd>
              <dt className="text-muted">Log loss</dt><dd className="text-right">{num(h.log_loss, 3)}</dd>
              <dt className="text-muted">Dir. acc.</dt><dd className="text-right">{pct(h.directional_accuracy)}</dd>
              <dt className="text-muted">ECE</dt><dd className="text-right">{num(h.ece, 3)}</dd>
              <dt className="text-muted">N</dt><dd className="text-right font-semibold">{h.sample_size.toLocaleString()}</dd>
            </dl>
          ) : (
            <p className="text-sm text-muted">No validated model (N = 0)</p>
          )}
          <p className="mt-2 truncate text-[10px] text-muted/70" title={h.model_version}>{h.model_version}</p>
        </Tile>
      </div>
    </div>
  );
}
