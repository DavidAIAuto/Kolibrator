import { OUTCOME_COLORS, OUTCOME_LABEL, pct } from "@/lib/prediction-view";
import { cn } from "@/lib/utils";

export function ProbabilityBar({ probabilities, highlight }: { probabilities: Record<string, number>; highlight?: string }) {
  const entries = Object.entries(probabilities);
  if (!entries.length) return <div className="h-3 rounded bg-border" />;
  return (
    <div>
      <div className="flex h-3 overflow-hidden rounded">
        {entries.map(([k, v]) => (
          <div key={k} style={{ width: `${v * 100}%` }} className={cn(OUTCOME_COLORS[k] ?? "bg-brand", k !== highlight && "opacity-50")} title={`${OUTCOME_LABEL[k] ?? k} ${pct(v)}`} />
        ))}
      </div>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
        {entries.map(([k, v]) => (
          <span key={k} className={cn("num text-xs", k === highlight ? "font-semibold text-fg" : "text-muted")}>
            <span className={cn("mr-1.5 inline-block h-2 w-2 rounded-sm", OUTCOME_COLORS[k] ?? "bg-brand")} />
            {OUTCOME_LABEL[k] ?? k.replaceAll("_", " ")} {pct(v)}
          </span>
        ))}
      </div>
    </div>
  );
}
