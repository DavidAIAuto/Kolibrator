"use client";

import { Bot, X } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { AIChatPanel } from "./AIChatPanel";

/** Spec §12.2: slide-over streaming chat bound to one prediction. */
export function AIChatDrawer({ predictionId, label = "Ask AI" }: { predictionId: string; label?: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="outline" size="sm" onClick={() => setOpen(true)}>
        <Bot className="h-3.5 w-3.5" /> {label}
      </Button>
      {open && (
        <div className="fixed inset-0 z-50 flex justify-end bg-black/60" onClick={() => setOpen(false)}>
          <aside
            className="flex h-full w-full max-w-md flex-col border-l border-border bg-surface"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex h-14 items-center justify-between border-b border-border px-4">
              <span className="flex items-center gap-2 text-sm font-semibold"><Bot className="h-4 w-4 text-brand" /> Research assistant</span>
              <Button variant="ghost" size="icon" onClick={() => setOpen(false)} aria-label="Close"><X className="h-4 w-4" /></Button>
            </div>
            <AIChatPanel predictionId={predictionId} className="flex-1" />
          </aside>
        </div>
      )}
    </>
  );
}
