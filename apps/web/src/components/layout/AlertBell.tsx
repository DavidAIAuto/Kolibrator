"use client";

import { Bell, CheckCheck, Loader2 } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { apiFetch, apiJson } from "@/lib/api-client";
import type { AlertFeed, AlertOut } from "@/lib/api-types";
import { getSSE } from "@/lib/sse";
import { cn, relativeTime } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

const RECONNECT_MS = 5000;

function linkFor(a: AlertOut): string {
  return a.prediction_id ? `/history?prediction=${a.prediction_id}` : "/watchlists";
}

/** Unread count + dropdown feed, kept live by the /alerts/stream SSE connection. */
export function AlertBell() {
  const status = useAuth((s) => s.status);
  const [feed, setFeed] = useState<AlertFeed | null>(null);
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const boxRef = useRef<HTMLDivElement>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setFeed(await apiJson<AlertFeed>("/api/v1/alerts?limit=20"));
    } catch {
      /* the bell stays usable; the next stream event retries */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (status !== "authenticated") return;
    const ctrl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const connect = async () => {
      try {
        for await (const ev of getSSE("/api/v1/alerts/stream", ctrl.signal)) {
          if (ev.event === "ready" || ev.event === "alert") await load();
        }
      } catch {
        /* network drop or 401 after refresh failed: retry below */
      }
      if (!ctrl.signal.aborted) timer = setTimeout(connect, RECONNECT_MS);
    };
    void connect();
    return () => {
      ctrl.abort();
      if (timer) clearTimeout(timer);
    };
  }, [status, load]);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: MouseEvent) => {
      if (boxRef.current && !boxRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDoc);
    return () => document.removeEventListener("mousedown", onDoc);
  }, [open]);

  const markRead = async (a: AlertOut) => {
    if (a.read_at) return;
    await apiFetch(`/api/v1/alerts/${a.id}/read`, { method: "POST" }).catch(() => undefined);
    void load();
  };
  const markAll = async () => {
    await apiFetch("/api/v1/alerts/read-all", { method: "POST" }).catch(() => undefined);
    void load();
  };

  const unread = feed?.unread ?? 0;
  return (
    <div ref={boxRef} className="relative">
      <Button
        variant="ghost"
        size="icon"
        aria-label={unread ? `Notifications, ${unread} unread` : "Notifications"}
        aria-expanded={open}
        onClick={() => {
          setOpen((o) => !o);
          if (!open) void load();
        }}
      >
        <Bell className="h-4 w-4" />
        {unread > 0 && (
          <span className="num absolute -right-0.5 -top-0.5 min-w-4 rounded-full bg-brand px-1 text-center text-[10px] font-semibold leading-4 text-black">
            {unread > 99 ? "99+" : unread}
          </span>
        )}
      </Button>
      {open && (
        <div className="absolute right-0 top-11 z-50 w-80 overflow-hidden rounded-lg border border-border bg-surface shadow-xl">
          <div className="flex items-center justify-between border-b border-border px-3 py-2">
            <span className="text-sm font-semibold">Alerts</span>
            <div className="flex items-center gap-1">
              {loading && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted" />}
              {unread > 0 && (
                <button onClick={markAll} className="flex items-center gap-1 rounded px-1.5 py-0.5 text-xs text-muted hover:text-fg">
                  <CheckCheck className="h-3.5 w-3.5" /> Mark all read
                </button>
              )}
            </div>
          </div>
          <ul className="max-h-96 overflow-y-auto">
            {feed && feed.items.length === 0 && (
              <li className="px-3 py-6 text-center text-sm text-muted">
                No alerts yet. Add rules to instruments on your <Link href="/watchlists" className="text-brand" onClick={() => setOpen(false)}>watchlists</Link>.
              </li>
            )}
            {feed?.items.map((a) => (
              <li key={a.id} className="border-b border-border/60 last:border-0">
                <Link
                  href={linkFor(a)}
                  onClick={() => {
                    void markRead(a);
                    setOpen(false);
                  }}
                  className={cn("block px-3 py-2.5 hover:bg-surface-hover", !a.read_at && "bg-brand/5")}
                >
                  <div className="flex items-start gap-2">
                    {!a.read_at && <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand" aria-label="unread" />}
                    <div className="min-w-0">
                      <p className="text-sm font-medium leading-snug">{a.title}</p>
                      {a.body && <p className="mt-0.5 line-clamp-2 text-xs text-muted">{a.body}</p>}
                      <p className="mt-1 text-[11px] text-muted">{relativeTime(a.delivered_at)}</p>
                    </div>
                  </div>
                </Link>
              </li>
            ))}
          </ul>
          <div className="border-t border-border px-3 py-2 text-right">
            <Link href="/settings" className="text-xs text-muted hover:text-fg" onClick={() => setOpen(false)}>
              Alert settings
            </Link>
          </div>
        </div>
      )}
    </div>
  );
}
