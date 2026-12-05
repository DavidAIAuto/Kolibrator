"use client";

import { CheckCircle2, Clock, Info, RefreshCw, TrendingDown, TrendingUp, XCircle } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ApiError, apiJson } from "@/lib/api-client";
import type { LiveBoardOut, LiveMatchOut } from "@/lib/api-types";
import { OUTCOME_LABEL, pct } from "@/lib/prediction-view";
import { cn, relativeTime } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

const REFRESH_MS = 30_000;
const FILTERS = ["LIVE", "UPCOMING", "FINISHED", "ALL"] as const;
type Filter = (typeof FILTERS)[number];

const isLive = (m: LiveMatchOut) => m.status === "LIVE" || m.status === "HT";
const inFilter: Record<Filter, (m: LiveMatchOut) => boolean> = {
  LIVE: isLive,
  UPCOMING: (m) => m.status === "UPCOMING",
  FINISHED: (m) => m.status === "FT",
  ALL: () => true,
};

function StatusChip({ m, tz }: { m: LiveMatchOut; tz?: string | null }) {
  if (m.status === "LIVE")
    return (
      <span className="flex items-center gap-1.5 text-xs font-semibold text-bear">
        <span className="h-2 w-2 animate-pulse rounded-full bg-bear" /> Live
        {m.clock && <span className="num font-medium text-fg">{m.clock}</span>}
      </span>
    );
  if (m.status === "HT") return <span className="text-xs font-semibold text-warn">Half-time</span>;
  if (m.status === "FT") return <span className="text-xs font-medium text-muted">Full time</span>;
  if (m.status === "UPCOMING")
    return (
      <span className="num text-xs text-muted">
        {new Date(m.kickoff_at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit", ...(tz ? { timeZone: tz } : {}) })}
      </span>
    );
  return <span className="text-xs text-muted">{m.status === "POSTPONED" ? "Postponed" : m.status === "CANCELLED" ? "Cancelled" : "Suspended"}</span>;
}

function Verdict({ v }: { v: LiveMatchOut["verdict"] }) {
  if (!v) return null;
  const map = {
    ON_TRACK: { icon: TrendingUp, text: "On track", cls: "text-bull border-bull/40 bg-bull/10" },
    OFF_TRACK: { icon: TrendingDown, text: "Not on track", cls: "text-warn border-warn/40 bg-warn/10" },
    RIGHT: { icon: CheckCircle2, text: "Forecast right", cls: "text-bull border-bull/40 bg-bull/10" },
    WRONG: { icon: XCircle, text: "Forecast wrong", cls: "text-bear border-bear/40 bg-bear/10" },
  } as const;
  const { icon: Icon, text, cls } = map[v];
  return (
    <span className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-medium", cls)}>
      <Icon className="h-3 w-3" /> {text}
    </span>
  );
}

function Score({ m }: { m: LiveMatchOut }) {
  if (m.home_score == null || m.away_score == null) return <span className="num text-muted">vs</span>;
  return (
    <span className={cn("num rounded bg-canvas px-2 py-0.5 text-base font-bold", isLive(m) && "text-brand")}>
      {m.home_score} – {m.away_score}
    </span>
  );
}

function MatchRow({ m, tz }: { m: LiveMatchOut; tz?: string | null }) {
  const f = m.forecast;
  return (
    <li className="grid grid-cols-[4.5rem_1fr] gap-x-3 gap-y-1.5 border-b border-border/60 px-4 py-3 last:border-0 sm:grid-cols-[4.5rem_1fr_auto]">
      <div className="pt-0.5"><StatusChip m={m} tz={tz} /></div>
      <div className="flex min-w-0 items-center gap-2">
        <span className="truncate text-right text-sm font-medium sm:w-40">{m.home}</span>
        <Score m={m} />
        <span className="truncate text-sm font-medium sm:w-40">{m.away}</span>
      </div>
      <div className="col-start-2 flex flex-wrap items-center gap-2 sm:col-start-3 sm:justify-end">
        {f ? (
          <span className="text-xs text-muted">
            Model: <span className="font-medium text-fg">{OUTCOME_LABEL[f.outcome] ?? f.outcome}</span>{" "}
            <span className="num">{pct(f.probabilities[f.outcome], 0)}</span>
          </span>
        ) : (
          <span className="text-xs text-muted/80">{m.forecast_note}</span>
        )}
        <Verdict v={m.verdict} />
      </div>
      {m.status === "FT" && m.ht_home != null && m.ht_away != null && (
        <div className="col-start-2 num text-[11px] text-muted">Half-time {m.ht_home} – {m.ht_away}</div>
      )}
    </li>
  );
}

export default function LivePage() {
  const tz = useAuth((s) => s.user?.timezone);
  const [board, setBoard] = useState<LiveBoardOut | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [filter, setFilter] = useState<Filter | null>(null);
  const [, tick] = useState(0);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setBoard(await apiJson<LiveBoardOut>("/api/v1/live/football"));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Could not load live scores.");
    } finally {
      setLoading(false);
    }
  }, []);

  // Refresh every 30 s while the page is visible; a quick tick keeps "updated X ago" honest.
  useEffect(() => {
    void load();
    const refresh = setInterval(() => {
      if (document.visibilityState === "visible") void load();
    }, REFRESH_MS);
    const clock = setInterval(() => tick((n) => n + 1), 5_000);
    const onVisible = () => document.visibilityState === "visible" && void load();
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      clearInterval(refresh);
      clearInterval(clock);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [load]);

  const matches = useMemo(() => board?.matches ?? [], [board]);
  const counts = useMemo(
    () => Object.fromEntries(FILTERS.map((f) => [f, matches.filter(inFilter[f]).length])) as Record<Filter, number>,
    [matches],
  );
  // Default to live matches when there are any, otherwise everything.
  const active: Filter = filter ?? (counts.LIVE > 0 ? "LIVE" : "ALL");
  const shown = useMemo(() => matches.filter(inFilter[active]), [matches, active]);
  const groups = useMemo(() => {
    const out = new Map<string, LiveMatchOut[]>();
    for (const m of shown) out.set(m.competition, [...(out.get(m.competition) ?? []), m]);
    return [...out.entries()];
  }, [shown]);

  const graded = matches.filter((m) => m.verdict === "RIGHT" || m.verdict === "WRONG");
  const right = graded.filter((m) => m.verdict === "RIGHT").length;

  return (
    <>
      <PageHeader
        title="Live goals"
        description="Today's matches in the top football leagues, next to the model's pre-match forecast. See while the match is on whether the forecast is on track, and whether it was right at full time."
        right={
          <div className="flex items-center gap-3">
            {board && <span className="text-xs text-muted">Updated {relativeTime(board.updated_at)}</span>}
            <Button variant="outline" size="sm" onClick={() => void load()} disabled={loading}>
              <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh
            </Button>
          </div>
        }
      />

      {error && <Card className="mb-4 border-bear/40 p-4 text-sm text-bear">{error}</Card>}
      {board && !board.available && (
        <Card className="mb-4 p-4 text-sm text-muted">Live scores aren&apos;t available right now. Please check back later.</Card>
      )}
      {board?.stale && (
        <Card className="mb-4 border-warn/40 p-3 text-sm text-warn">
          The live score feed isn&apos;t responding, so these scores may be out of date.
        </Card>
      )}

      {board?.available && (
        <>
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap gap-2">
              {FILTERS.map((f) => (
                <button
                  key={f}
                  onClick={() => setFilter(f)}
                  className={cn(
                    "rounded-md border px-3 py-1.5 text-xs",
                    f === active ? "border-brand bg-brand/10 text-fg" : "border-border text-muted hover:text-fg",
                  )}
                >
                  {f === "LIVE" ? "Live now" : f === "UPCOMING" ? "Coming up" : f === "FINISHED" ? "Finished" : "All"}{" "}
                  <span className="num text-muted">{counts[f]}</span>
                </button>
              ))}
            </div>
            {graded.length > 0 && (
              <span className="text-sm">
                Forecasts right today: <span className="num font-semibold">{right} of {graded.length}</span>
              </span>
            )}
          </div>

          {groups.length === 0 && (
            <Card className="p-6 text-sm text-muted">
              {active === "LIVE" ? "No matches are being played right now." : "No matches here."}
            </Card>
          )}
          <div className="space-y-4">
            {groups.map(([comp, ms]) => (
              <Card key={comp} className="overflow-hidden">
                <h3 className="border-b border-border px-4 py-2 text-sm font-semibold">{comp}</h3>
                <ul>{ms.map((m) => <MatchRow key={m.id} m={m} tz={tz} />)}</ul>
              </Card>
            ))}
          </div>

          <p className="mt-4 flex items-start gap-1.5 text-xs text-muted">
            <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            Scores come from a free live feed and can lag a few minutes behind the TV. The minute (~67&apos;) is estimated from the
            kick-off and the end of half-time, so it can be a few minutes off the referee&apos;s clock. Forecasts are made before kick-off
            and never change during the match. <Clock className="ml-1 mt-0.5 h-3.5 w-3.5 shrink-0" /> The page refreshes itself every 30 seconds.
          </p>
        </>
      )}
    </>
  );
}
