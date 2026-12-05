import { ShieldAlert } from "lucide-react";
import { abstentionText } from "@/lib/plain-language";

/** Shown instead of a direction whenever no forecast was issued. */
export function AbstentionBanner({ reason }: { reason: string | null }) {
  return (
    <div role="status" className="flex gap-3 rounded-lg border border-warn/40 bg-warn/10 p-4">
      <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0 text-warn" />
      <div>
        <p className="text-sm font-semibold text-warn">No forecast for this one</p>
        <p className="mt-1 text-sm text-fg/90">{abstentionText(reason)}</p>
        <p className="mt-2 text-xs text-muted">
          This is deliberate: we hold back when something important is missing (reliable data, or a model that has proven it beats
          guessing) or a major scheduled event is about to move the price. Weak but valid signals are still shown, marked as a slight lean.
        </p>
      </div>
    </div>
  );
}
