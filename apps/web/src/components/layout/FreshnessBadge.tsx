"use client";

import { useEffect, useState } from "react";
import type { FreshnessStatus } from "@/lib/api-types";
import { cn, relativeTime } from "@/lib/utils";

const STYLES: Record<FreshnessStatus, { label: string; cls: string; dot: string; pulse?: boolean }> = {
  LIVE: { label: "LIVE", cls: "border-bull/40 text-bull", dot: "bg-bull", pulse: true },
  DELAYED_15M: { label: "DELAYED 15M", cls: "border-warn/40 text-warn", dot: "bg-warn" },
  EOD: { label: "EOD", cls: "border-sky-500/40 text-sky-400", dot: "bg-sky-400" },
  STALE: { label: "STALE", cls: "border-warn/50 text-warn", dot: "bg-warn" },
  UNAVAILABLE: { label: "UNAVAILABLE", cls: "border-bear/40 text-bear", dot: "bg-bear" },
};

/** Spec §12.2: rendered top-right on every data card and chart. */
export function FreshnessBadge({
  status,
  timestamp,
  className,
}: {
  status: FreshnessStatus;
  timestamp?: string | null;
  className?: string;
}) {
  const s = STYLES[status];
  // Re-render every 30s so the relative age stays honest.
  const [, tick] = useState(0);
  useEffect(() => {
    const id = setInterval(() => tick((n) => n + 1), 30_000);
    return () => clearInterval(id);
  }, []);

  return (
    <span
      title={timestamp ? new Date(timestamp).toUTCString() : "No successful update recorded"}
      className={cn(
        "num inline-flex items-center gap-1.5 rounded border px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wider",
        s.cls,
        className,
      )}
    >
      <span className="relative flex h-1.5 w-1.5">
        {s.pulse && <span className={cn("absolute inline-flex h-full w-full animate-ping rounded-full opacity-60", s.dot)} />}
        <span className={cn("relative inline-flex h-1.5 w-1.5 rounded-full", s.dot)} />
      </span>
      {s.label}
      {timestamp !== undefined && <span className="normal-case text-muted">· {relativeTime(timestamp)}</span>}
    </span>
  );
}
