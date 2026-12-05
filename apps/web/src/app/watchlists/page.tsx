"use client";

import { BellPlus, Loader2, Pencil, Plus, Trash2, X } from "lucide-react";
import Link from "next/link";
import { useEffect, useState } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { InstrumentPicker } from "@/components/prediction/InstrumentPicker";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError, apiFetch, apiJson } from "@/lib/api-client";
import type { AlertRule, WatchlistItemOut, WatchlistOut } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_LABEL, OUTCOME_TEXT, pct } from "@/lib/prediction-view";
import { cn, relativeTime } from "@/lib/utils";

const DOMAINS = ["FOREX", "STOCK"] as const;
const HORIZONS: Record<string, string[]> = { FOREX: ["15m", "1h", "4h", "1d", "1w"], STOCK: ["1d", "1w", "1m"] };
const selectCls = "h-9 rounded-md border border-border bg-canvas px-2 text-sm";

const errText = (e: unknown) => (e instanceof ApiError ? e.detail : "Something went wrong");
const fmtPrice = (p: number | null | undefined) => (p == null ? "—" : p < 20 ? p.toFixed(5) : p.toFixed(2));

function describe(r: AlertRule): string {
  if (r.type === "PRICE_CROSS") return `Price goes ${r.direction === "ABOVE" ? "above" : "below"} ${fmtPrice(r.level)}`;
  if (r.type === "EVENT_IMMINENT") return `Major economic news within ${r.within_hours ?? 2}h`;
  const h = r.horizon ? `${r.horizon} ` : "";
  return `New ${h}forecast with at least ${Math.round((r.min_probability ?? 0.55) * 100)}% and ${(r.min_confidence ?? "MODERATE").toLowerCase()} confidence`;
}

function RuleEditor({ wid, item, onSaved }: { wid: string; item: WatchlistItemOut; onSaved: (it: WatchlistItemOut) => void }) {
  const [rules, setRules] = useState<AlertRule[]>(item.rules);
  const [kind, setKind] = useState<AlertRule["type"]>("PRICE_CROSS");
  const [level, setLevel] = useState(item.last_price ? String(item.last_price) : "");
  const [direction, setDirection] = useState<"ABOVE" | "BELOW">("ABOVE");
  const [horizon, setHorizon] = useState("");
  const [minConf, setMinConf] = useState<"LOW" | "MODERATE" | "HIGH">("MODERATE");
  const [minProb, setMinProb] = useState("55");
  const [hours, setHours] = useState("2");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const dirty = JSON.stringify(rules) !== JSON.stringify(item.rules);

  const add = () => {
    setError(null);
    let r: AlertRule;
    if (kind === "PRICE_CROSS") {
      const lv = Number(level);
      if (!(lv > 0)) return setError("Enter a price above zero");
      r = { type: "PRICE_CROSS", level: lv, direction, enabled: true } as AlertRule;
    } else if (kind === "EVENT_IMMINENT") {
      const h = Number(hours);
      if (!(h >= 1 && h <= 72)) return setError("Hours must be between 1 and 72");
      r = { type: "EVENT_IMMINENT", within_hours: h, enabled: true } as AlertRule;
    } else {
      const p = Number(minProb) / 100;
      if (!(p >= 0.34 && p <= 0.99)) return setError("Minimum chance must be between 34% and 99%");
      r = { type: "PREDICTION_SIGNAL", horizon: horizon || null, min_confidence: minConf, min_probability: p, enabled: true } as AlertRule;
    }
    if (rules.length >= 10) return setError("Up to 10 alerts per instrument");
    setRules([...rules, r]);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      onSaved(
        await apiJson<WatchlistItemOut>(`/api/v1/watchlists/${wid}/items/${item.id}/rules`, {
          method: "PUT",
          body: JSON.stringify({ rules }),
        }),
      );
    } catch (e) {
      setError(errText(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3 bg-canvas p-4">
      <ul className="space-y-1.5">
        {rules.length === 0 && <li className="text-sm text-muted">No alerts on {item.symbol} yet.</li>}
        {rules.map((r, i) => (
          <li key={r.id ?? `new-${i}`} className="flex items-center gap-3 text-sm">
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                checked={r.enabled !== false}
                onChange={(e) => setRules(rules.map((x, j) => (j === i ? { ...x, enabled: e.target.checked } : x)))}
                className="accent-[var(--color-brand)]"
              />
              <span className={cn(r.enabled === false && "text-muted line-through")}>{describe(r)}</span>
            </label>
            <button onClick={() => setRules(rules.filter((_, j) => j !== i))} aria-label="Remove alert" className="text-muted hover:text-bear">
              <X className="h-3.5 w-3.5" />
            </button>
          </li>
        ))}
      </ul>

      <div className="flex flex-wrap items-end gap-2 border-t border-border pt-3">
        <label className="text-xs text-muted">
          Alert me when
          <select aria-label="Alert type" value={kind} onChange={(e) => setKind(e.target.value as AlertRule["type"])} className={cn(selectCls, "mt-1 block")}>
            <option value="PRICE_CROSS">the price crosses a level</option>
            <option value="PREDICTION_SIGNAL">a confident new forecast appears</option>
            {item.domain === "FOREX" && <option value="EVENT_IMMINENT">major economic news is coming</option>}
          </select>
        </label>
        {kind === "PRICE_CROSS" && (
          <>
            <select aria-label="Direction" value={direction} onChange={(e) => setDirection(e.target.value as "ABOVE" | "BELOW")} className={selectCls}>
              <option value="ABOVE">goes above</option>
              <option value="BELOW">goes below</option>
            </select>
            <Input aria-label="Price level" inputMode="decimal" value={level} onChange={(e) => setLevel(e.target.value)} className="h-9 w-32" />
          </>
        )}
        {kind === "PREDICTION_SIGNAL" && (
          <>
            <select aria-label="Horizon" value={horizon} onChange={(e) => setHorizon(e.target.value)} className={selectCls}>
              <option value="">any horizon</option>
              {HORIZONS[item.domain]?.map((h) => <option key={h} value={h}>{h}</option>)}
            </select>
            <select aria-label="Minimum confidence" value={minConf} onChange={(e) => setMinConf(e.target.value as "LOW" | "MODERATE" | "HIGH")} className={selectCls}>
              <option value="LOW">any confidence</option>
              <option value="MODERATE">moderate or high confidence</option>
              <option value="HIGH">high confidence only</option>
            </select>
            <label className="flex items-center gap-1 text-sm text-muted">
              at least
              <Input aria-label="Minimum chance in percent" inputMode="numeric" value={minProb} onChange={(e) => setMinProb(e.target.value)} className="h-9 w-16" />%
            </label>
          </>
        )}
        {kind === "EVENT_IMMINENT" && (
          <label className="flex items-center gap-1 text-sm text-muted">
            within
            <Input aria-label="Hours before the release" inputMode="numeric" value={hours} onChange={(e) => setHours(e.target.value)} className="h-9 w-16" />
            hours
          </label>
        )}
        <Button variant="outline" size="sm" onClick={add}><Plus className="h-3.5 w-3.5" /> Add</Button>
        <div className="flex-1" />
        <Button size="sm" onClick={save} disabled={!dirty || saving}>
          {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />} Save alerts
        </Button>
      </div>
      {error && <p className="text-sm text-bear">{error}</p>}
      <p className="text-xs text-muted">
        Alerts are checked every 5 minutes. After an alert fires, the same alert stays quiet for your cooldown period (see{" "}
        <Link href="/settings" className="text-brand">Settings</Link>).
      </p>
    </div>
  );
}

export default function WatchlistsPage() {
  const { data, loading, error, reload } = useApi<WatchlistOut[]>("/api/v1/watchlists");
  const [lists, setLists] = useState<WatchlistOut[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [renaming, setRenaming] = useState<string | null>(null);
  const [domain, setDomain] = useState<(typeof DOMAINS)[number]>("FOREX");
  const [symbol, setSymbol] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => {
    if (!data) return;
    setLists(data);
    setActiveId((cur) => (cur && data.some((w) => w.id === cur) ? cur : data[0]?.id ?? null));
  }, [data]);

  const active = lists.find((w) => w.id === activeId) ?? null;
  const patchActive = (fn: (w: WatchlistOut) => WatchlistOut) => setLists((ls) => ls.map((w) => (w.id === activeId ? fn(w) : w)));

  const run = async (fn: () => Promise<void>) => {
    setMsg(null);
    try {
      await fn();
    } catch (e) {
      setMsg(errText(e));
    }
  };

  const create = () =>
    run(async () => {
      const name = newName.trim();
      if (!name) return;
      const w = await apiJson<WatchlistOut>("/api/v1/watchlists", { method: "POST", body: JSON.stringify({ name }) });
      setLists((ls) => [...ls, w]);
      setActiveId(w.id);
      setNewName("");
    });

  const rename = (w: WatchlistOut, name: string) =>
    run(async () => {
      const out = await apiJson<WatchlistOut>(`/api/v1/watchlists/${w.id}`, { method: "PATCH", body: JSON.stringify({ name }) });
      setLists((ls) => ls.map((x) => (x.id === w.id ? out : x)));
      setRenaming(null);
    });

  const remove = (w: WatchlistOut) =>
    run(async () => {
      if (!window.confirm(`Delete the watchlist "${w.name}" and its alerts?`)) return;
      const res = await apiFetch(`/api/v1/watchlists/${w.id}`, { method: "DELETE" });
      if (!res.ok) throw new ApiError(res.status, "Could not delete the watchlist");
      setLists((ls) => ls.filter((x) => x.id !== w.id));
      setActiveId(null);
      reload();
    });

  const addItem = () =>
    run(async () => {
      if (!active || !symbol) return;
      const it = await apiJson<WatchlistItemOut>(`/api/v1/watchlists/${active.id}/items`, {
        method: "POST",
        body: JSON.stringify({ domain, symbol }),
      });
      patchActive((w) => ({ ...w, items: [...w.items, it].sort((a, b) => a.symbol.localeCompare(b.symbol)) }));
      setSymbol("");
    });

  const removeItem = (it: WatchlistItemOut) =>
    run(async () => {
      if (!active) return;
      const res = await apiFetch(`/api/v1/watchlists/${active.id}/items/${it.id}`, { method: "DELETE" });
      if (!res.ok) throw new ApiError(res.status, "Could not remove the instrument");
      patchActive((w) => ({ ...w, items: w.items.filter((x) => x.id !== it.id) }));
    });

  return (
    <>
      <PageHeader title="Watchlists" description="Keep an eye on the instruments you care about and get told when something happens." />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {lists.map((w) =>
          renaming === w.id ? (
            <form
              key={w.id}
              onSubmit={(e) => {
                e.preventDefault();
                const v = new FormData(e.currentTarget).get("name");
                if (typeof v === "string" && v.trim()) void rename(w, v.trim());
              }}
            >
              <Input name="name" defaultValue={w.name} autoFocus onBlur={() => setRenaming(null)} className="h-8 w-40" aria-label="Watchlist name" />
            </form>
          ) : (
            <button
              key={w.id}
              onClick={() => setActiveId(w.id)}
              onDoubleClick={() => setRenaming(w.id)}
              className={cn("rounded-md border px-3 py-1.5 text-sm", w.id === activeId ? "border-brand bg-brand/10 text-fg" : "border-border text-muted hover:text-fg")}
            >
              {w.name} <span className="num text-xs text-muted">{w.items.length}</span>
            </button>
          ),
        )}
        <form
          className="flex items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void create();
          }}
        >
          <Input value={newName} onChange={(e) => setNewName(e.target.value)} placeholder="New watchlist" maxLength={80} className="h-8 w-40" aria-label="New watchlist name" />
          <Button size="sm" variant="outline" type="submit" disabled={!newName.trim()}><Plus className="h-3.5 w-3.5" /> Create</Button>
        </form>
      </div>

      {(error || msg) && <p className="mb-3 text-sm text-bear">{msg ?? error}</p>}
      {loading && !lists.length && <Loader2 className="h-5 w-5 animate-spin text-muted" />}
      {!loading && lists.length === 0 && (
        <Card className="p-6 text-sm text-muted">Create your first watchlist above, then add currency pairs or stocks to it.</Card>
      )}

      {active && (
        <Card className="overflow-hidden">
          <div className="flex flex-wrap items-center gap-2 border-b border-border p-3">
            <h3 className="font-semibold">{active.name}</h3>
            <Button variant="ghost" size="icon" onClick={() => setRenaming(active.id)} aria-label="Rename watchlist"><Pencil className="h-3.5 w-3.5" /></Button>
            <Button variant="ghost" size="icon" onClick={() => void remove(active)} aria-label="Delete watchlist"><Trash2 className="h-3.5 w-3.5" /></Button>
            <div className="flex-1" />
            <Segmented options={DOMAINS} value={domain} onChange={(d) => { setDomain(d); setSymbol(""); }} />
            <div className="w-56">
              <InstrumentPicker domain={domain} value={symbol} onChange={setSymbol} placeholder={domain === "FOREX" ? "Find a currency pair" : "Find a stock"} />
            </div>
            <Button size="sm" onClick={() => void addItem()} disabled={!symbol}><Plus className="h-3.5 w-3.5" /> Add</Button>
          </div>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-[11px] uppercase tracking-wider text-muted">
                <tr className="border-b border-border">
                  {["Instrument", "Last price", "Latest forecast", "Alerts", ""].map((h) => (
                    <th key={h} className="whitespace-nowrap px-4 py-2 text-left font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {active.items.length === 0 && (
                  <tr><td colSpan={5} className="px-4 py-6 text-muted">Nothing on this watchlist yet. Search for an instrument above and add it.</td></tr>
                )}
                {active.items.map((it) => {
                  const p = it.latest_prediction;
                  const on = it.rules.filter((r) => r.enabled !== false).length;
                  return [
                    <tr key={it.id} className="border-b border-border/60">
                      <td className="px-4 py-2">
                        <div className="font-medium">{it.symbol}</div>
                        <div className="text-xs text-muted">{it.display_name}</div>
                      </td>
                      <td className="num px-4 py-2">
                        {fmtPrice(it.last_price)}
                        <div className="text-xs text-muted">{it.last_price_at ? relativeTime(it.last_price_at) : "no data yet"}</div>
                      </td>
                      <td className="px-4 py-2">
                        {p ? (
                          <Link href={`/history?prediction=${p.id}`} className="hover:underline">
                            {p.abstained ? (
                              <span className="text-muted">No forecast ({p.horizon})</span>
                            ) : (
                              <span className={OUTCOME_TEXT[p.predicted_outcome]}>
                                {OUTCOME_LABEL[p.predicted_outcome] ?? p.predicted_outcome} {pct(p.top_probability, 0)} · {p.horizon}
                              </span>
                            )}
                            <div className="text-xs text-muted">{relativeTime(p.created_at)}</div>
                          </Link>
                        ) : (
                          <span className="text-muted">None yet</span>
                        )}
                      </td>
                      <td className="px-4 py-2">
                        <button onClick={() => setEditing(editing === it.id ? null : it.id)} className="flex items-center gap-1.5 text-sm text-muted hover:text-fg">
                          <BellPlus className="h-4 w-4" />
                          {on ? `${on} active` : "Set up"}
                        </button>
                      </td>
                      <td className="px-4 py-2 text-right">
                        <Button variant="ghost" size="icon" onClick={() => void removeItem(it)} aria-label={`Remove ${it.symbol}`}><Trash2 className="h-3.5 w-3.5" /></Button>
                      </td>
                    </tr>,
                    editing === it.id && (
                      <tr key={`${it.id}-rules`} className="border-b border-border/60">
                        <td colSpan={5} className="p-0">
                          <RuleEditor
                            wid={active.id}
                            item={it}
                            onSaved={(saved) => {
                              patchActive((w) => ({ ...w, items: w.items.map((x) => (x.id === saved.id ? saved : x)) }));
                              setEditing(null);
                            }}
                          />
                        </td>
                      </tr>
                    ),
                  ];
                })}
              </tbody>
            </table>
          </div>
        </Card>
      )}
    </>
  );
}
