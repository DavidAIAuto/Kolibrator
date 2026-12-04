import { ShieldAlert } from "lucide-react";

/** Spec §12.2: replaces directional arrows whenever abstained === true. */
export function AbstentionBanner({ reason }: { reason: string | null }) {
  return (
    <div role="status" className="flex gap-3 rounded-lg border border-warn/40 bg-warn/10 p-4">
      <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-warn" />
      <div>
        <p className="text-sm font-semibold text-warn">No forecast for this one</p>
        <p className="mt-1 text-sm text-fg/90">{reason ?? "The engine declined to forecast."}</p>
        <p className="mt-2 text-xs text-muted">
          This is deliberate: the engine only stays silent when it is missing what it needs (no tested model, poor or missing
          data, or a major scheduled event about to hit the price). Weak but valid signals are still shown, marked as a slight lean.
        </p>
      </div>
    </div>
  );
}
