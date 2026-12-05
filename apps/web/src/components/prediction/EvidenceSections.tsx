import { AlertTriangle, ArrowDownRight, ArrowUpRight, Ban, Minus } from "lucide-react";
import { Card, CardHeader } from "@/components/ui/card";
import type { EvidencePack } from "@/lib/api-types";
import { featureLabel, missingLabel, signalText } from "@/lib/plain-language";
import { cn } from "@/lib/utils";

const DIR_ICON = { BULLISH: ArrowUpRight, HOME: ArrowUpRight, OVER: ArrowUpRight, BEARISH: ArrowDownRight, AWAY: ArrowDownRight, UNDER: ArrowDownRight, NEUTRAL: Minus } as const;
const DIR_TONE = { BULLISH: "text-bull", HOME: "text-bull", OVER: "text-bull", BEARISH: "text-bear", AWAY: "text-bear", UNDER: "text-bear", NEUTRAL: "text-muted" } as const;

export function EvidenceSections({ pack }: { pack: EvidencePack }) {
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card>
        <CardHeader title="What drives this forecast" subtitle="The factors that weighed most, and which way they point" />
        <ul className="divide-y divide-border">
          {(pack.abstained || pack.top_drivers.length === 0) && (
            <li className="px-4 py-3 text-sm text-muted">{pack.abstained ? "No forecast was issued, so there are no drivers to show." : "Not available for this forecast."}</li>
          )}
          {!pack.abstained && pack.top_drivers.map((d) => {
            const Icon = DIR_ICON[d.direction];
            return (
              <li key={d.feature_name} className="flex items-center gap-3 px-4 py-2.5">
                <Icon className={cn("h-4 w-4 shrink-0", DIR_TONE[d.direction])} />
                <div className="min-w-0 flex-1">
                  <p className="truncate text-xs">{featureLabel(d.feature_name)}</p>
                  <p className="truncate text-[11px] text-muted">{d.note}</p>
                </div>
                                <div className="h-1.5 w-16 overflow-hidden rounded bg-border">
                  <div className="h-full bg-brand" style={{ width: `${d.weight * 100}%` }} />
                </div>
              </li>
            );
          })}
        </ul>
      </Card>
      <div className="space-y-4">
        <ListCard title="Points against" icon={AlertTriangle} tone="text-warn" items={pack.conflicting_signals.map(signalText)} empty="Nothing notable." />
        <ListCard title="Missing information" icon={Ban} tone="text-bear" items={pack.missing_fields.map(missingLabel)} empty="Nothing missing." />
        <ListCard title="This forecast is wrong if" icon={Minus} tone="text-muted" items={pack.invalidation_criteria.map(signalText)} empty="No specific trigger." />
      </div>
    </div>
  );
}

function ListCard({ title, icon: Icon, tone, items, empty }: { title: string; icon: typeof AlertTriangle; tone: string; items: string[]; empty: string }) {
  return (
    <Card>
      <CardHeader title={title} />
      <ul className="space-y-1.5 px-4 py-3">
        {items.length === 0 && <li className="text-sm text-muted">{empty}</li>}
        {items.map((s) => (
          <li key={s} className="flex gap-2 text-sm">
            <Icon className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", tone)} />
            <span>{s}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}
