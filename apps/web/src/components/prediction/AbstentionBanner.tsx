import { ShieldAlert } from "lucide-react";

/** Spec §12.2: replaces directional arrows whenever abstained === true. */
export function AbstentionBanner({ reason }: { reason: string | null }) {
  return (
    <div role="status" className="flex gap-3 rounded-lg border border-warn/40 bg-warn/10 p-4">
      <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-warn" />
      <div>
        <p className="text-sm font-semibold text-warn">No directional forecast issued</p>
        <p className="mt-1 text-sm text-fg/90">{reason ?? "The engine abstained."}</p>
        <p className="mt-2 text-xs text-muted">
          Abstention is deliberate: the system declines when data quality, separation or event risk make a forecast unreliable.
        </p>
      </div>
    </div>
  );
}
