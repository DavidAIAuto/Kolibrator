import { Construction } from "lucide-react";
import { Card } from "@/components/ui/card";
import { PageHeader } from "./PageHeader";

export function PhasePlaceholder({
  title,
  description,
  phase,
  planned,
}: {
  title: string;
  description: string;
  phase: number;
  planned: string[];
}) {
  return (
    <>
      <PageHeader title={title} description={description} />
      <Card className="p-6">
        <div className="flex items-center gap-2 text-warn">
          <Construction className="h-4 w-4" />
          <span className="text-sm font-medium">Arrives in Phase {phase}</span>
        </div>
        <ul className="mt-4 space-y-1.5 text-sm text-muted">
          {planned.map((p) => (
            <li key={p} className="flex gap-2">
              <span className="text-brand">›</span>
              {p}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}
