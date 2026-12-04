"use client";

import { Bot, Loader2, Send, ShieldAlert, Square, Wrench } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api-client";
import { postSSE } from "@/lib/sse";
import { cn } from "@/lib/utils";

interface Msg {
  role: "user" | "assistant";
  content: string;
  tools?: string[];
  notice?: string;
  error?: string;
}

const SUGGESTIONS = [
  "Why did the engine reach this outcome?",
  "Which signals conflict with the forecast?",
  "How reliable has this model been historically?",
  "What would invalidate this view?",
];

export function AIChatPanel({ predictionId, className }: { predictionId?: string | null; className?: string }) {
  const [msgs, setMsgs] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const abort = useRef<AbortController | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  // Block bodies: effects must return nothing or a cleanup function, and recent Chrome
  // versions return a Promise from scrollIntoView (React then throws "destroy is not a function").
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [msgs]);
  useEffect(() => {
    setMsgs([]);
  }, [predictionId]);

  async function send(text: string) {
    if (!text.trim() || busy) return;
    const history = [...msgs, { role: "user" as const, content: text.trim() }];
    setMsgs([...history, { role: "assistant", content: "", tools: [] }]);
    setInput("");
    setBusy(true);
    abort.current = new AbortController();
    const patch = (fn: (m: Msg) => Msg) =>
      setMsgs((cur) => [...cur.slice(0, -1), fn(cur[cur.length - 1])]);
    try {
      for await (const ev of postSSE(
        "/api/v1/ai/chat",
        { messages: history.map(({ role, content }) => ({ role, content })), prediction_id: predictionId ?? null },
        abort.current.signal,
      )) {
        if (ev.event === "token") patch((m) => ({ ...m, content: m.content + String(ev.data.text ?? "") }));
        else if (ev.event === "tool") patch((m) => ({ ...m, tools: [...(m.tools ?? []), String(ev.data.name)] }));
        else if (ev.event === "verification") patch((m) => ({ ...m, notice: String(ev.data.notice) }));
        else if (ev.event === "refusal") patch((m) => ({ ...m, error: String(ev.data.detail) }));
        else if (ev.event === "error") patch((m) => ({ ...m, error: `${ev.data.code}: ${ev.data.detail}` }));
      }
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError"))
        patch((m) => ({ ...m, error: e instanceof ApiError ? e.detail : "Stream failed" }));
    } finally {
      setBusy(false);
      abort.current = null;
    }
  }

  return (
    <div className={cn("flex min-h-0 flex-col", className)}>
      <div className="flex-1 space-y-4 overflow-y-auto p-4">
        {msgs.length === 0 && (
          <div className="space-y-3 py-6 text-center">
            <Bot className="mx-auto h-8 w-8 text-brand" />
            <p className="text-sm text-muted">
              {predictionId ? "Ask about the selected prediction. Answers are grounded in its evidence pack." : "Ask about methodology, or open a prediction to discuss it."}
            </p>
            <div className="flex flex-wrap justify-center gap-2">
              {(predictionId ? SUGGESTIONS : SUGGESTIONS.slice(2, 3)).map((s) => (
                <button key={s} onClick={() => send(s)} className="rounded-full border border-border px-3 py-1 text-xs text-muted hover:border-brand/50 hover:text-fg">
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}
        {msgs.map((m, i) => (
          <div key={i} className={cn("max-w-[90%] rounded-lg px-3 py-2 text-sm", m.role === "user" ? "ml-auto bg-brand/15" : "bg-surface-hover")}>
            {m.tools && m.tools.length > 0 && (
              <p className="mb-1 flex items-center gap-1 text-[11px] text-muted">
                <Wrench className="h-3 w-3" /> {m.tools.join(", ")}
              </p>
            )}
            <p className="whitespace-pre-wrap leading-relaxed">
              {m.content || (busy && i === msgs.length - 1 ? <Loader2 className="h-4 w-4 animate-spin text-muted" /> : null)}
            </p>
            {m.notice && (
              <p className="mt-2 flex gap-1.5 rounded border border-warn/40 bg-warn/10 p-2 text-xs text-warn">
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" /> {m.notice}
              </p>
            )}
            {m.error && <p className="mt-2 text-xs text-bear">{m.error}</p>}
          </div>
        ))}
        <div ref={bottom} />
      </div>
      <form
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          void send(input);
        }}
        className="flex gap-2 border-t border-border p-3"
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask the research assistant…"
          className="h-10 flex-1 rounded-md border border-border bg-canvas px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-brand/60"
        />
        {busy ? (
          <Button type="button" variant="outline" size="icon" onClick={() => abort.current?.abort()} aria-label="Stop">
            <Square className="h-4 w-4" />
          </Button>
        ) : (
          <Button type="submit" size="icon" aria-label="Send" disabled={!input.trim()}>
            <Send className="h-4 w-4" />
          </Button>
        )}
      </form>
      <p className="px-3 pb-2 text-[10px] text-muted/70">Decision support only. Not financial, investment or betting advice.</p>
    </div>
  );
}
