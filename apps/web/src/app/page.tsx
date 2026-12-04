"use client";

import { CandlestickChart, LineChart, RefreshCw, Trophy, type LucideIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { FreshnessBadge } from "@/components/layout/FreshnessBadge";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardHeader } from "@/components/ui/card";
import { apiJson, ApiError } from "@/lib/api-client";
import type { PredictionListItem, ProviderStatus } from "@/lib/api-types";
import { cn } from "@/lib/utils";

const DOMAINS: { title: string; key: string; icon: LucideIcon; providers: string[]; scope: string }[] = [
  { title: "Forex", key: "FOREX", icon: CandlestickChart, providers: ["twelvedata"], scope: "15m to 1w · ~290 majors, minors and exotics" },
  { title: "Stocks", key: "STOCK", icon: LineChart, providers: ["twelvedata", "fmp"], scope: "1d / 1w / 1m · every NASDAQ & NYSE stock and US ETF" },
  { title: "Sports", key: "SPORTS", icon: Trophy, providers: ["footballdata", "oddsapi"], scope: "Pre-match · 40+ football leagues and cups" },
];

function providerState(p: ProviderStatus): string {
  if (!p.implemented) return "adapter pending";
  if (!p.configured) return "API key missing";
  if (p.circuit_open) return "circuit open";
  if (p.circuit_open === null) return "cache unreachable";
  return p.last_success_at ? "healthy" : "no calls yet";
}

export default function OverviewPage() {
  const [providers, setProviders] = useState<ProviderStatus[] | null>(null);
  const [preds, setPreds] = useState<PredictionListItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      setProviders(await apiJson<ProviderStatus[]>("/api/v1/system/providers"));
      setPreds(await apiJson<PredictionListItem[]>("/api/v1/predictions?limit=200"));
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.detail : "Failed to load provider status");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const byName = new Map(providers?.map((p) => [p.name, p]));

  return (
    <>
      <PageHeader
        title="Overview"
        description="Data-feed health and live forecast coverage across the three specialist engines."
        right={
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            <RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} />
            Refresh
          </Button>
        }
      />

      {error && (
        <Card className="mb-6 border-bear/40 p-4 text-sm text-bear">
          {error}
        </Card>
      )}

      <div className="grid gap-4 md:grid-cols-3">
        {DOMAINS.map(({ title, key, icon: Icon, providers: names, scope }) => {
          const now = Date.now();
          const live = preds.filter((p) => p.domain === key && new Date(p.expires_at).getTime() > now);
          const directional = live.filter((p) => !p.abstained).length;
          const feeds = names.map((n) => byName.get(n)).filter((p): p is ProviderStatus => !!p);
          const primary = feeds[0];
          return (
            <Card key={title}>
              <CardHeader
                title={
                  <span className="flex items-center gap-2">
                    <Icon className="h-4 w-4 text-brand" />
                    {title}
                  </span>
                }
                subtitle={scope}
                right={primary && <FreshnessBadge status={primary.freshness} timestamp={primary.last_success_at} />}
              />
              <div className="px-4 py-4">
                <p className="text-xs uppercase tracking-wider text-muted/70">Active predictions</p>
                <p className="num mt-1 text-2xl font-semibold">{directional}</p>
                <p className="mt-1 text-xs text-muted">
                  {live.length - directional} abstained · {preds.filter((p) => p.domain === key).length} recorded in total
                </p>
              </div>
            </Card>
          );
        })}
      </div>

      <Card className="mt-6">
        <CardHeader title="Data providers" subtitle="Circuit-breaker and last-success state from the API" />
        <div className="divide-y divide-border">
          {!providers && !error && <p className="px-4 py-6 text-sm text-muted">Loading…</p>}
          {providers?.map((p) => (
            <div key={p.name} className="flex flex-wrap items-center gap-3 px-4 py-3">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">{p.label}</p>
                <p className="text-xs text-muted">{p.category}</p>
              </div>
              <span className="text-xs text-muted">{providerState(p)}</span>
              <FreshnessBadge status={p.freshness} timestamp={p.last_success_at} />
            </div>
          ))}
        </div>
      </Card>
    </>
  );
}
