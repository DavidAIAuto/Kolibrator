"use client";

import { Loader2, Sparkles } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { AIExplanation } from "@/lib/api-types";

const EXPL_LABEL = {
  supporting_drivers: "What supports it",
  conflicting_signals: "What argues against it",
  data_limitations: "Limits of the data",
  invalidation_triggers: "What would prove it wrong",
} as const;

export function ExplanationCard({ predictionId, initial }: { predictionId: string; initial?: AIExplanation | null }) {
  const [expl, setExpl] = useState<AIExplanation | null>(initial ?? null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  async function run() {
    setBusy(true);
    setErr(null);
    try {
      setExpl(await apiJson<AIExplanation>(`/api/v1/ai/predictions/${predictionId}/explain`, { method: "POST" }));
    } catch (e) {
      setErr(e instanceof ApiError ? e.detail : "The explanation could not be created. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card>
      <CardHeader
        title={<span className="flex items-center gap-2"><Sparkles className="h-4 w-4 text-brand" /> AI explanation</span>}
        subtitle="A plain-language summary of this forecast. Every percentage it quotes is checked automatically."
        right={!expl && <Button size="sm" onClick={run} disabled={busy}>{busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />}Explain</Button>}
      />
      <div className="space-y-3 p-4 text-sm">
        {err && <p className="text-bear">{err}</p>}
        {!expl && !err && <p className="text-muted">Get a short explanation of why the forecast looks the way it does. The AI only explains; it never changes the chances.</p>}
        {expl && (
          <>
            <p className="leading-relaxed">{expl.executive_summary}</p>
            {(["supporting_drivers", "conflicting_signals", "data_limitations", "invalidation_triggers"] as const).map((k) =>
              expl[k].length ? (
                <div key={k}>
                  <p className="text-[11px] font-semibold uppercase tracking-wider text-muted">{EXPL_LABEL[k]}</p>
                  <ul className="mt-1 list-disc space-y-0.5 pl-5">
                    {expl[k].map((s) => <li key={s}>{s}</li>)}
                  </ul>
                </div>
              ) : null,
            )}
            <p className="border-t border-border pt-2 text-[11px] text-muted">{expl.disclaimer}</p>
          </>
        )}
      </div>
    </Card>
  );
}
