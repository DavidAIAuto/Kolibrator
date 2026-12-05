"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useState } from "react";
import { AIChatPanel } from "@/components/ai/AIChatPanel";
import { PageHeader } from "@/components/layout/PageHeader";
import { Card, CardHeader } from "@/components/ui/card";
import type { PredictionListItem } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_LABEL, OUTCOME_TEXT } from "@/lib/prediction-view";
import { cn, isUuid } from "@/lib/utils";

function Assistant() {
  const raw = useSearchParams().get("prediction");
  const initial = isUuid(raw) ? raw : null;
  const [pid, setPid] = useState<string | null>(initial);
  const { data } = useApi<PredictionListItem[]>("/api/v1/predictions?limit=30");
  return (
    <div className="grid gap-4 lg:grid-cols-[300px_1fr]">
      <Card className="h-fit">
        <CardHeader title="Talk about" subtitle="Pick a forecast to focus the conversation" />
        <div className="max-h-[65vh] overflow-y-auto">
          <button onClick={() => setPid(null)} className={cn("w-full border-b border-border px-4 py-2 text-left text-sm hover:bg-surface-hover", !pid && "bg-brand/10")}>
            How the forecasts work
          </button>
          {data?.map((p) => (
            <button key={p.id} onClick={() => setPid(p.id)} className={cn("flex w-full justify-between gap-2 border-b border-border px-4 py-2 text-left text-sm hover:bg-surface-hover", pid === p.id && "bg-brand/10")}>
              <span className="truncate">{p.asset_label} <span className="text-muted">· {p.horizon}</span></span>
              <span className={cn("text-xs", OUTCOME_TEXT[p.predicted_outcome])}>{OUTCOME_LABEL[p.predicted_outcome] ?? p.predicted_outcome}</span>
            </button>
          ))}
        </div>
      </Card>
      <Card className="flex h-[72vh] flex-col">
        <AIChatPanel predictionId={pid} className="flex-1" />
      </Card>
    </div>
  );
}

export default function AssistantPage() {
  return (
    <>
      <PageHeader
        title="AI Research Assistant"
        description="Ask questions about any forecast in plain language. The assistant explains and compares forecasts but never changes them, and every percentage it quotes is checked automatically."
      />
      <Suspense>
        <Assistant />
      </Suspense>
    </>
  );
}
