"use client";

import { Info, Loader2, Plus, RefreshCw, Trash2, X } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { PageHeader } from "@/components/layout/PageHeader";
import { InstrumentPicker } from "@/components/prediction/InstrumentPicker";
import { Segmented } from "@/components/prediction/Segmented";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { ApiError, apiFetch, apiJson } from "@/lib/api-client";
import type { BetOut, BetQuote, OrderOut, OrderPreview, PortfolioDetail, PortfolioSummary } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { OUTCOME_LABEL, bookmakerLabel, pct } from "@/lib/prediction-view";
import { cn, fmtTime, isUuid } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

const SERIES = "#F97316";
const GRID = "#242936";
const AXIS_TEXT = "#8B93A7";
const SURFACE = "#12141A";

const usd = (v: number | null | undefined, sign = false) =>
  v == null ? "—" : `${sign && v > 0 ? "+" : ""}${v.toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 2 })}`;
const px = (v: number | null | undefined) => (v == null ? "—" : v < 20 ? v.toFixed(5) : v.toFixed(2));
const tone = (v: number | null | undefined) => (v == null || v === 0 ? "" : v > 0 ? "text-bull" : "text-bear");
const errText = (e: unknown) => (e instanceof ApiError ? e.detail : "Something went wrong");
const STATUS_LABEL: Record<string, string> = {
  OPEN: "Open",
  PENDING: "Waiting to fill",
  CLOSED: "Closed",
  CLOSED_SL: "Stopped out",
  CLOSED_TP: "Target hit",
  CANCELLED: "Cancelled",
  WON: "Won",
  LOST: "Lost",
};

function Tile({ label, value, sub, className }: { label: string; value: string; sub?: string; className?: string }) {
  return (
    <Card className="p-4">
      <div className="text-[11px] uppercase tracking-wider text-muted">{label}</div>
      <div className={cn("num mt-1 text-xl font-semibold", className)}>{value}</div>
      {sub && <div className="text-xs text-muted">{sub}</div>}
    </Card>
  );
}

// ------------------------------------------------------------------ equity curve
function EquityTooltip({ active, payload }: { active?: boolean; payload?: { payload: { t: number; equity: number } }[] }) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <div className="rounded-md border border-border bg-surface px-3 py-2 text-xs shadow-lg">
      <div className="text-muted">{new Date(p.t).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })}</div>
      <div className="num font-medium">{usd(p.equity)}</div>
    </div>
  );
}

function EquityChart({ d }: { d: PortfolioDetail }) {
  const data = d.equity.map((p) => ({ t: new Date(p.time).getTime(), equity: p.equity }));
  return (
    <Card className="p-4">
      <h3 className="font-semibold">Equity over time</h3>
      <p className="mb-3 text-xs text-muted">Steps at each closed trade or settled bet; the last point includes open positions at today&apos;s price.</p>
      <div className="h-56" role="img" aria-label="Portfolio equity over time">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={data} margin={{ top: 8, right: 16, bottom: 4, left: 8 }}>
            <CartesianGrid stroke={GRID} strokeWidth={1} vertical={false} />
            <XAxis
              type="number"
              dataKey="t"
              scale="time"
              domain={["dataMin", "dataMax"]}
              tickFormatter={(v: number) => new Date(v).toLocaleDateString(undefined, { month: "short", day: "numeric" })}
              stroke={GRID}
              tick={{ fill: AXIS_TEXT, fontSize: 11 }}
              minTickGap={40}
            />
            <YAxis
              domain={["auto", "auto"]}
              tickFormatter={(v: number) => `$${Math.round(v).toLocaleString()}`}
              stroke={GRID}
              tick={{ fill: AXIS_TEXT, fontSize: 11 }}
              width={72}
            />
            <ReferenceLine y={d.summary.starting_capital} stroke={AXIS_TEXT} strokeWidth={1} label={{ value: "Start", position: "insideTopLeft", fill: AXIS_TEXT, fontSize: 11 }} />
            <Tooltip content={<EquityTooltip />} cursor={{ stroke: GRID }} />
            <Line
              type="stepAfter"
              dataKey="equity"
              stroke={SERIES}
              strokeWidth={2}
              strokeLinejoin="round"
              dot={data.length <= 30 ? { r: 4, fill: SERIES, stroke: SURFACE, strokeWidth: 2 } : false}
              activeDot={{ r: 6, fill: SERIES, stroke: SURFACE, strokeWidth: 2 }}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ order ticket
interface TicketInit {
  domain?: string | null;
  symbol?: string | null;
  side?: string | null;
  sl?: string | null;
  tp?: string | null;
  prediction?: string | null;
}

function OrderTicket({ pid, init, onPlaced }: { pid: string; init: TicketInit; onPlaced: () => void }) {
  const [domain, setDomain] = useState<"FOREX" | "STOCK">(init.domain === "STOCK" ? "STOCK" : "FOREX");
  const [symbol, setSymbol] = useState(init.symbol ?? "");
  const [side, setSide] = useState<"BUY" | "SELL">(init.side === "SELL" ? "SELL" : "BUY");
  const [type, setType] = useState<"MARKET" | "LIMIT">("MARKET");
  const [qty, setQty] = useState(domain === "FOREX" ? "10000" : "10");
  const [limit, setLimit] = useState("");
  const [sl, setSl] = useState(init.sl ?? "");
  const [tp, setTp] = useState(init.tp ?? "");
  const [preview, setPreview] = useState<OrderPreview | null>(null);
  const [previewErr, setPreviewErr] = useState<string | null>(null);
  const [placing, setPlacing] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const prediction = init.prediction ?? null;

  const body = useMemo(() => {
    const n = (s: string) => (s.trim() === "" ? null : Number(s));
    return {
      domain,
      symbol,
      side,
      order_type: type,
      quantity: Number(qty),
      limit_price: type === "LIMIT" ? n(limit) : null,
      stop_loss: n(sl),
      take_profit: n(tp),
      prediction_id: prediction,
    };
  }, [domain, symbol, side, type, qty, limit, sl, tp, prediction]);

  useEffect(() => {
    setPreview(null);
    setPreviewErr(null);
    if (!symbol || !(body.quantity > 0) || (type === "LIMIT" && !body.limit_price)) return;
    const h = setTimeout(() => {
      apiJson<OrderPreview>(`/api/v1/paper/portfolios/${pid}/orders/preview`, { method: "POST", body: JSON.stringify(body) })
        .then(setPreview)
        .catch((e) => setPreviewErr(errText(e)));
    }, 350);
    return () => clearTimeout(h);
  }, [pid, body, symbol, type]);

  const place = async () => {
    setPlacing(true);
    setDone(null);
    setPreviewErr(null);
    try {
      const o = await apiJson<OrderOut>(`/api/v1/paper/portfolios/${pid}/orders`, { method: "POST", body: JSON.stringify(body) });
      setDone(o.status === "PENDING" ? `Limit order placed for ${o.symbol}. It fills if the price reaches ${px(o.limit_price)}.` : `${o.side === "BUY" ? "Bought" : "Sold"} ${o.quantity} ${o.symbol} at ${px(o.entry_price)}.`);
      onPlaced();
    } catch (e) {
      setPreviewErr(errText(e));
    } finally {
      setPlacing(false);
    }
  };

  return (
    <Card className="p-4">
      <h3 className="mb-3 font-semibold">New order</h3>
      {prediction && <p className="mb-3 flex items-center gap-1.5 text-xs text-muted"><Info className="h-3.5 w-3.5" /> Pre-filled from a forecast. Check every field before placing.</p>}
      <div className="space-y-3">
        <div className="flex flex-wrap gap-2">
          <Segmented options={["FOREX", "STOCK"] as const} value={domain} onChange={(d) => { setDomain(d); setSymbol(""); setQty(d === "FOREX" ? "10000" : "10"); }} />
          <Segmented options={["BUY", "SELL"] as const} value={side} onChange={setSide} />
          <Segmented options={["MARKET", "LIMIT"] as const} value={type} onChange={setType} />
        </div>
        <InstrumentPicker domain={domain} value={symbol} onChange={setSymbol} placeholder={domain === "FOREX" ? "Currency pair" : "Stock"} />
        <div className="grid grid-cols-2 gap-2">
          <label className="text-xs text-muted">
            {domain === "FOREX" ? "Units of the first currency" : "Shares"}
            <Input inputMode="decimal" value={qty} onChange={(e) => setQty(e.target.value)} className="mt-1 h-9" />
          </label>
          {type === "LIMIT" && (
            <label className="text-xs text-muted">
              Limit price
              <Input inputMode="decimal" value={limit} onChange={(e) => setLimit(e.target.value)} className="mt-1 h-9" />
            </label>
          )}
          <label className="text-xs text-muted">
            Stop-loss (optional)
            <Input inputMode="decimal" value={sl} onChange={(e) => setSl(e.target.value)} className="mt-1 h-9" />
          </label>
          <label className="text-xs text-muted">
            Take-profit (optional)
            <Input inputMode="decimal" value={tp} onChange={(e) => setTp(e.target.value)} className="mt-1 h-9" />
          </label>
        </div>

        {preview && (
          <dl className="num grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 rounded-md border border-border bg-canvas p-3 text-xs">
            <dt className="text-muted">Price now (mid)</dt><dd className="text-right">{px(preview.mid)}</dd>
            <dt className="text-muted">Expected fill</dt><dd className="text-right">{px(preview.fill_price)}</dd>
            <dt className="text-muted">Spread cost</dt><dd className="text-right">{usd(preview.spread_cost)}</dd>
            <dt className="text-muted">Slippage</dt><dd className="text-right">{usd(preview.slippage_cost)}</dd>
            <dt className="text-muted">Commission</dt><dd className="text-right">{usd(preview.commission)}</dd>
            <dt className="text-muted">Position size</dt><dd className="text-right">{usd(preview.notional_usd)}</dd>
            <dt className="text-muted">Margin needed / free</dt><dd className="text-right">{usd(preview.margin_required_usd)} / {usd(preview.margin_available_usd)}</dd>
            <dt className="col-span-2 mt-1 text-[11px] text-muted">Price as of {fmtTime(preview.price_time)}. Placing the order fetches a fresh price first.</dt>
          </dl>
        )}
        {(preview?.problem || previewErr) && <p className="text-sm text-bear">{preview?.problem ?? previewErr}</p>}
        {done && <p className="text-sm text-bull">{done}</p>}
        <Button className="w-full" onClick={place} disabled={placing || !symbol || !(body.quantity > 0) || (preview != null && !preview.ok)}>
          {placing && <Loader2 className="h-4 w-4 animate-spin" />} {side === "BUY" ? "Buy" : "Sell"} {symbol || ""} (simulated)
        </Button>
        <p className="text-[11px] text-muted">Simulated only. No real order is sent anywhere.</p>
      </div>
    </Card>
  );
}

function Positions({ orders, tz, onClose }: { orders: OrderOut[]; tz?: string | null; onClose: (o: OrderOut) => void }) {
  const live = orders.filter((o) => o.status === "OPEN" || o.status === "PENDING");
  const done = orders.filter((o) => !(o.status === "OPEN" || o.status === "PENDING"));
  const head = (cols: string[]) => (
    <thead className="text-[11px] uppercase tracking-wider text-muted">
      <tr className="border-b border-border">{cols.map((h) => <th key={h} className="whitespace-nowrap px-3 py-2 text-left font-medium">{h}</th>)}</tr>
    </thead>
  );
  return (
    <Card className="overflow-x-auto">
      <h3 className="border-b border-border p-3 font-semibold">Open positions</h3>
      <table className="w-full text-sm">
        {head(["Instrument", "Side", "Size", "Entry", "Now", "Stop / target", "P&L", ""])}
        <tbody className="num">
          {live.length === 0 && <tr><td colSpan={8} className="px-3 py-4 text-muted">No open positions.</td></tr>}
          {live.map((o) => (
            <tr key={o.id} className="border-b border-border/60">
              <td className="px-3 py-2 font-sans">{o.symbol}<div className="text-xs text-muted">{STATUS_LABEL[o.status] ?? o.status}</div></td>
              <td className={cn("px-3 py-2", o.side === "BUY" ? "text-bull" : "text-bear")}>{o.side}</td>
              <td className="px-3 py-2">{o.quantity.toLocaleString()}</td>
              <td className="px-3 py-2">{o.status === "PENDING" ? `limit ${px(o.limit_price)}` : px(o.entry_price)}</td>
              <td className="px-3 py-2">{px(o.mark_price)}</td>
              <td className="px-3 py-2 text-muted">{px(o.stop_loss)} / {px(o.take_profit)}</td>
              <td className={cn("px-3 py-2", tone(o.unrealized_pnl))}>{usd(o.unrealized_pnl, true)}</td>
              <td className="px-3 py-2 text-right">
                <Button variant="outline" size="sm" onClick={() => onClose(o)}>{o.status === "PENDING" ? "Cancel" : "Close"}</Button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <h3 className="border-y border-border p-3 font-semibold">Closed</h3>
      <table className="w-full text-sm">
        {head(["Closed", "Instrument", "Side", "Size", "Entry → exit", "Costs", "Result", "P&L"])}
        <tbody className="num">
          {done.length === 0 && <tr><td colSpan={8} className="px-3 py-4 text-muted">Nothing closed yet.</td></tr>}
          {done.map((o) => (
            <tr key={o.id} className="border-b border-border/60">
              <td className="whitespace-nowrap px-3 py-2 text-muted">{fmtTime(o.closed_at, tz)}</td>
              <td className="px-3 py-2 font-sans">{o.symbol}</td>
              <td className="px-3 py-2">{o.side}</td>
              <td className="px-3 py-2">{o.quantity.toLocaleString()}</td>
              <td className="px-3 py-2">{px(o.entry_price)} → {px(o.exit_price)}</td>
              <td className="px-3 py-2 text-muted">{usd(o.spread_cost + o.slippage_cost + o.commission_cost)}</td>
              <td className="px-3 py-2 font-sans text-muted">{STATUS_LABEL[o.status] ?? o.status}</td>
              <td className={cn("px-3 py-2", tone(o.realized_pnl))}>{usd(o.realized_pnl, true)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

// ------------------------------------------------------------------ bets
function BetTicket({ pid, predictionId, onPlaced, onClose }: { pid: string; predictionId: string; onPlaced: () => void; onClose: () => void }) {
  const [sel, setSel] = useState<"HOME" | "DRAW" | "AWAY">("HOME");
  const [book, setBook] = useState<string | null>(null);
  const [quote, setQuote] = useState<BetQuote | null>(null);
  const [stake, setStake] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setErr(null);
    apiJson<BetQuote>(`/api/v1/paper/portfolios/${pid}/bets/quote`, {
      method: "POST",
      body: JSON.stringify({ prediction_id: predictionId, selection: sel, bookmaker: book }),
    })
      .then((q) => {
        setQuote(q);
        setStake(q.suggested_stake ? String(q.suggested_stake) : "");
      })
      .catch((e) => {
        setQuote(null);
        setErr(errText(e));
      });
  }, [pid, predictionId, sel, book]);

  const place = async () => {
    if (!quote) return;
    setBusy(true);
    setErr(null);
    try {
      await apiJson<BetOut>(`/api/v1/paper/portfolios/${pid}/bets`, {
        method: "POST",
        body: JSON.stringify({ prediction_id: predictionId, selection: sel, bookmaker: quote.bookmaker, stake: Number(stake) }),
      });
      onPlaced();
      onClose();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="p-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="font-semibold">Paper bet{quote ? `: ${quote.fixture}` : ""}</h3>
        <Button variant="ghost" size="icon" onClick={onClose} aria-label="Close bet ticket"><X className="h-4 w-4" /></Button>
      </div>
      <div className="space-y-3">
        <Segmented options={["HOME", "DRAW", "AWAY"] as const} value={sel} onChange={(v) => { setSel(v); setBook(null); }} />
        {quote && (
          <>
            <label className="block text-xs text-muted">
              Bookmaker
              <select value={quote.bookmaker} onChange={(e) => setBook(e.target.value)} className="mt-1 block h-9 w-full rounded-md border border-border bg-canvas px-2 text-sm">
                {quote.books.map((b) => <option key={b.bookmaker} value={b.bookmaker}>{bookmakerLabel(b.bookmaker)} · {b.odds.toFixed(2)}</option>)}
              </select>
            </label>
            <dl className="num grid grid-cols-[1fr_auto] gap-x-4 gap-y-1 rounded-md border border-border bg-canvas p-3 text-xs">
              <dt className="text-muted">Forecast chance of {OUTCOME_LABEL[sel]?.toLowerCase() ?? sel}</dt><dd className="text-right">{pct(quote.model_probability)}</dd>
              <dt className="text-muted">Odds</dt><dd className="text-right">{quote.odds.toFixed(2)} (implies {pct(1 / quote.odds)})</dd>
              <dt className="text-muted">Expected value per 1 USD</dt><dd className={cn("text-right", tone(quote.ev_pct))}>{quote.ev_pct > 0 ? "+" : ""}{quote.ev_pct.toFixed(1)}%</dd>
              <dt className="text-muted">Suggested stake (quarter-Kelly)</dt><dd className="text-right">{usd(quote.suggested_stake)}</dd>
              <dt className="text-muted">Bankroll / stake cap (5%)</dt><dd className="text-right">{usd(quote.bankroll)} / {usd(quote.max_stake)}</dd>
            </dl>
            {quote.ev_pct <= 0 ? (
              <p className="text-sm text-muted">At these odds the forecast sees no edge, so this bet is not allowed. Try another outcome or bookmaker.</p>
            ) : (
              <label className="block text-xs text-muted">
                Stake (USD)
                <Input inputMode="decimal" value={stake} onChange={(e) => setStake(e.target.value)} className="mt-1 h-9" />
              </label>
            )}
          </>
        )}
        {err && <p className="text-sm text-bear">{err}</p>}
        <Button className="w-full" onClick={place} disabled={busy || !quote || quote.ev_pct <= 0 || !(Number(stake) > 0)}>
          {busy && <Loader2 className="h-4 w-4 animate-spin" />} Place paper bet
        </Button>
        <p className="text-[11px] text-muted">Simulated only. Kick-off closes betting; bets settle automatically after the final whistle.</p>
      </div>
    </Card>
  );
}

function Bets({ bets, tz }: { bets: BetOut[]; tz?: string | null }) {
  const settled = bets.filter((b) => b.clv_pct != null);
  const avgClv = settled.length ? settled.reduce((a, b) => a + (b.clv_pct ?? 0), 0) / settled.length : null;
  return (
    <Card className="overflow-x-auto">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border p-3">
        <h3 className="font-semibold">Bets</h3>
        {avgClv != null && (
          <span className="text-xs text-muted">
            Average closing-line value: <span className={cn("num", tone(avgClv))}>{avgClv > 0 ? "+" : ""}{avgClv.toFixed(1)}%</span> over {settled.length} bets.
            Consistently beating the closing price is the best early sign of a real edge.
          </span>
        )}
      </div>
      <table className="w-full text-sm">
        <thead className="text-[11px] uppercase tracking-wider text-muted">
          <tr className="border-b border-border">
            {["Match", "Pick", "Odds", "Stake", "Edge at bet", "Closing value", "Result", "Return"].map((h) => (
              <th key={h} className="whitespace-nowrap px-3 py-2 text-left font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody className="num">
          {bets.length === 0 && <tr><td colSpan={8} className="px-3 py-4 text-muted">No bets yet. Open a match on the Sports page and choose “Paper bet”.</td></tr>}
          {bets.map((b) => (
            <tr key={b.id} className="border-b border-border/60">
              <td className="px-3 py-2 font-sans">{b.fixture}<div className="text-xs text-muted">{fmtTime(b.kickoff_at, tz)}{b.score ? ` · ${b.score}` : ""}</div></td>
              <td className="px-3 py-2 font-sans">{OUTCOME_LABEL[b.selection] ?? b.selection}<div className="text-xs text-muted">{bookmakerLabel(b.bookmaker)}</div></td>
              <td className="px-3 py-2">{b.odds_taken.toFixed(2)}</td>
              <td className="px-3 py-2">{usd(b.stake_amount)}</td>
              <td className={cn("px-3 py-2", tone(b.ev_pct_at_placement))}>{b.ev_pct_at_placement.toFixed(1)}%</td>
              <td className={cn("px-3 py-2", tone(b.clv_pct))}>{b.clv_pct == null ? "—" : `${b.clv_pct > 0 ? "+" : ""}${b.clv_pct.toFixed(1)}%`}</td>
              <td className="px-3 py-2 font-sans">{STATUS_LABEL[b.status] ?? b.status}</td>
              <td className={cn("px-3 py-2", b.payout != null && tone(b.payout - b.stake_amount))}>{b.payout == null ? "—" : usd(b.payout)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

// ------------------------------------------------------------------ page
function PaperTrading() {
  const tz = useAuth((s) => s.user?.timezone);
  const params = useSearchParams();
  const router = useRouter();
  const rawBet = params.get("bet");
  const betFor = isUuid(rawBet) ? rawBet : null;
  const ticketInit: TicketInit = {
    domain: params.get("domain"),
    symbol: params.get("symbol"),
    side: params.get("side"),
    sl: params.get("sl"),
    tp: params.get("tp"),
    prediction: isUuid(params.get("prediction")) ? params.get("prediction") : null,
  };
  const ticketKey = params.toString();

  const { data: list, error: listErr, reload: reloadList } = useApi<PortfolioSummary[]>("/api/v1/paper/portfolios");
  const [activeId, setActiveId] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [group, setGroup] = useState<"TRADING" | "SPORTS">(betFor ? "SPORTS" : "TRADING");
  const [capital, setCapital] = useState("10000");
  const [msg, setMsg] = useState<string | null>(null);

  // Pick a portfolio that fits what was asked for (a bet needs a football portfolio).
  useEffect(() => {
    if (!list) return;
    setActiveId((cur) => {
      if (cur && list.some((p) => p.id === cur)) return cur;
      const want = betFor ? "SPORTS" : "TRADING";
      return (list.find((p) => p.domain_group === want) ?? list[0])?.id ?? null;
    });
  }, [list, betFor]);

  const { data: d, error, loading, reload } = useApi<PortfolioDetail>(activeId ? `/api/v1/paper/portfolios/${activeId}` : null);
  const refresh = useCallback(() => {
    reload();
    reloadList();
  }, [reload, reloadList]);

  const create = async () => {
    setMsg(null);
    try {
      const p = await apiJson<PortfolioSummary>("/api/v1/paper/portfolios", {
        method: "POST",
        body: JSON.stringify({ name: name.trim(), domain_group: group, starting_capital: Number(capital) }),
      });
      setName("");
      setActiveId(p.id);
      reloadList();
    } catch (e) {
      setMsg(errText(e));
    }
  };

  const remove = async () => {
    if (!d || !window.confirm(`Delete "${d.summary.name}" and its whole history?`)) return;
    await apiFetch(`/api/v1/paper/portfolios/${d.summary.id}`, { method: "DELETE" });
    setActiveId(null);
    reloadList();
  };

  const closeOrder = async (o: OrderOut) => {
    setMsg(null);
    try {
      await apiJson<OrderOut>(`/api/v1/paper/orders/${o.id}/close`, { method: "POST" });
      refresh();
    } catch (e) {
      setMsg(errText(e));
    }
  };

  const s = d?.summary;
  const isSports = s?.domain_group === "SPORTS";
  return (
    <>
      <PageHeader
        title="Paper Trading & Betting"
        description="Practise with simulated money. Costs (spread, slippage, commission) are applied so results are realistic; nothing real is ever bought, sold or bet."
        right={activeId ? <Button variant="outline" size="sm" onClick={refresh}><RefreshCw className={cn("h-3.5 w-3.5", loading && "animate-spin")} /> Refresh</Button> : undefined}
      />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        {list?.map((p) => (
          <button
            key={p.id}
            onClick={() => setActiveId(p.id)}
            className={cn("rounded-md border px-3 py-1.5 text-sm", p.id === activeId ? "border-brand bg-brand/10" : "border-border text-muted hover:text-fg")}
          >
            {p.name} <span className="text-xs text-muted">{p.domain_group === "SPORTS" ? "football" : "trading"}</span>
          </button>
        ))}
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); void create(); }}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="New portfolio" maxLength={80} className="h-8 w-36" aria-label="Portfolio name" />
          <Segmented options={["TRADING", "SPORTS"] as const} value={group} onChange={setGroup} />
          <Input value={capital} onChange={(e) => setCapital(e.target.value)} inputMode="numeric" className="h-8 w-24" aria-label="Starting capital in USD" />
          <Button size="sm" variant="outline" type="submit" disabled={!name.trim() || !(Number(capital) >= 100)}><Plus className="h-3.5 w-3.5" /> Create</Button>
        </form>
      </div>

      {(listErr || error || msg) && <p className="mb-3 text-sm text-bear">{msg ?? error ?? listErr}</p>}
      {list && list.length === 0 && (
        <Card className="mb-4 p-6 text-sm text-muted">
          Create a portfolio above to start. Choose <b>TRADING</b> for currencies and stocks, or <b>SPORTS</b> for football bets.
        </Card>
      )}

      {s && d && (
        <>
          <div className="mb-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
            <Tile label="Equity" value={usd(s.equity)} sub={`Started with ${usd(s.starting_capital)}`} />
            <Tile label="Total return" value={pct((s.equity - s.starting_capital) / s.starting_capital)} className={tone(s.equity - s.starting_capital)} />
            <Tile label="Realised P&L" value={usd(s.realized_pnl, true)} className={tone(s.realized_pnl)} sub={isSports ? `${s.pending_bets} bets waiting` : undefined} />
            <Tile label={isSports ? "Bankroll available" : "Open P&L"} value={isSports ? usd(s.cash) : usd(s.unrealized_pnl, true)} className={isSports ? "" : tone(s.unrealized_pnl)} sub={isSports ? undefined : `${s.open_positions} open positions`} />
          </div>

          <div className="mb-4 grid gap-4 xl:grid-cols-[2fr_1fr]">
            <EquityChart d={d} />
            {isSports ? (
              betFor ? (
                <BetTicket pid={s.id} predictionId={betFor} onPlaced={refresh} onClose={() => router.replace("/paper-trading")} />
              ) : (
                <Card className="p-4 text-sm text-muted">To place a paper bet, open a match on the Sports page and choose “Paper bet” under its forecast.</Card>
              )
            ) : (
              <OrderTicket key={ticketKey} pid={s.id} init={ticketInit} onPlaced={refresh} />
            )}
          </div>

          {isSports ? <Bets bets={d.bets} tz={tz} /> : <Positions orders={d.orders} tz={tz} onClose={closeOrder} />}

          <div className="mt-4 flex justify-end">
            <Button variant="ghost" size="sm" onClick={remove}><Trash2 className="h-3.5 w-3.5" /> Delete portfolio</Button>
          </div>
        </>
      )}
      {betFor && list && !list.some((p) => p.domain_group === "SPORTS") && (
        <p className="text-sm text-muted">Create a SPORTS portfolio above to place this paper bet.</p>
      )}
    </>
  );
}

export default function PaperTradingPage() {
  return (
    <Suspense>
      <PaperTrading />
    </Suspense>
  );
}
