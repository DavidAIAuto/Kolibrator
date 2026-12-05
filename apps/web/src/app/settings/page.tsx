"use client";

import { Bell, CheckCircle2, Clock, Globe, Loader2, Mail, Send, Unlink } from "lucide-react";
import { useEffect, useMemo, useState, type ReactNode } from "react";
import { PageHeader } from "@/components/layout/PageHeader";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { ApiError, apiFetch, apiJson } from "@/lib/api-client";
import type { ChannelTestResult, SettingsOut, TelegramLink } from "@/lib/api-types";
import { useApi } from "@/lib/hooks";
import { fmtTime } from "@/lib/utils";
import { useAuth } from "@/stores/auth";

type Channel = "in_app" | "email" | "telegram";
const COOLDOWNS = [
  [15, "15 minutes"],
  [60, "1 hour"],
  [240, "4 hours"],
  [720, "12 hours"],
  [1440, "1 day"],
] as const;

const errText = (e: unknown) => (e instanceof ApiError ? e.detail : "Something went wrong");

function Toggle({ checked, disabled, onChange, label }: { checked: boolean; disabled?: boolean; onChange: (v: boolean) => void; label: string }) {
  return (
    <button
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors disabled:opacity-40 ${checked ? "bg-brand" : "bg-border"}`}
    >
      <span className={`absolute top-0.5 h-4 w-4 rounded-full bg-white transition-transform ${checked ? "translate-x-4" : "translate-x-0.5"}`} />
    </button>
  );
}

function Row({ icon, title, desc, children }: { icon: ReactNode; title: string; desc: ReactNode; children: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start gap-3 border-b border-border/60 py-4 last:border-0">
      <div className="mt-0.5 text-muted">{icon}</div>
      <div className="min-w-0 flex-1">
        <div className="text-sm font-medium">{title}</div>
        <div className="mt-0.5 text-xs text-muted">{desc}</div>
      </div>
      <div className="flex items-center gap-2">{children}</div>
    </div>
  );
}

export default function SettingsPage() {
  const { data, error, reload } = useApi<SettingsOut>("/api/v1/settings");
  const setTz = useAuth((s) => s.setTimezone);
  const [s, setS] = useState<SettingsOut | null>(null);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [link, setLink] = useState<TelegramLink | null>(null);

  useEffect(() => {
    if (data) setS(data);
  }, [data]);

  const zones = useMemo(() => {
    try {
      return Intl.supportedValuesOf("timeZone");
    } catch {
      return ["UTC"];
    }
  }, []);

  // While a Telegram link is open, check every few seconds whether pairing finished.
  useEffect(() => {
    if (!link || s?.telegram_linked) return;
    const t = setInterval(reload, 4000);
    return () => clearInterval(t);
  }, [link, s?.telegram_linked, reload]);
  useEffect(() => {
    if (s?.telegram_linked) setLink(null);
  }, [s?.telegram_linked]);

  const update = async (patch: Partial<SettingsOut>, label: string) => {
    setBusy(label);
    setMsg(null);
    try {
      const out = await apiJson<SettingsOut>("/api/v1/settings", { method: "PUT", body: JSON.stringify(patch) });
      setS(out);
      if (patch.timezone) setTz(out.timezone);
      setMsg({ ok: true, text: "Saved" });
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(null);
    }
  };

  const test = async (ch: Channel) => {
    setBusy(`test-${ch}`);
    setMsg(null);
    try {
      const r = await apiJson<ChannelTestResult>(`/api/v1/settings/test/${ch}`, { method: "POST" });
      setMsg(
        r.delivered
          ? { ok: true, text: ch === "in_app" ? "Test alert sent. Check the bell at the top." : "Test message sent." }
          : { ok: false, text: r.detail ?? "Not delivered" },
      );
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(null);
    }
  };

  const connectTelegram = async () => {
    setBusy("tg");
    setMsg(null);
    try {
      const l = await apiJson<TelegramLink>("/api/v1/settings/telegram/link", { method: "POST" });
      setLink(l);
      window.open(l.url, "_blank", "noopener,noreferrer");
    } catch (e) {
      setMsg({ ok: false, text: errText(e) });
    } finally {
      setBusy(null);
    }
  };

  const disconnectTelegram = async () => {
    setBusy("tg");
    try {
      await apiFetch("/api/v1/settings/telegram", { method: "DELETE" });
      reload();
    } finally {
      setBusy(null);
    }
  };

  const spin = (k: string) => busy === k && <Loader2 className="h-3.5 w-3.5 animate-spin" />;

  return (
    <>
      <PageHeader title="Settings" description="Your account, how alerts reach you, and how often." />
      {error && <p className="mb-3 text-sm text-bear">{error}</p>}
      {!s ? (
        <Loader2 className="h-5 w-5 animate-spin text-muted" />
      ) : (
        <div className="grid gap-4 xl:grid-cols-2">
          <Card className="px-4">
            <h3 className="pt-4 font-semibold">Alert channels</h3>
            <Row icon={<Bell className="h-4 w-4" />} title="In the app" desc="Alerts appear under the bell at the top of every page.">
              <Button variant="ghost" size="sm" onClick={() => test("in_app")} disabled={!!busy}>{spin("test-in_app")} Send test</Button>
              <Toggle label="In-app alerts" checked={s.in_app_enabled} disabled={!!busy} onChange={(v) => update({ in_app_enabled: v }, "in_app")} />
            </Row>
            <Row
              icon={<Mail className="h-4 w-4" />}
              title="Email"
              desc={s.email_available ? <>Sent to {s.email}.</> : "Email is not set up on this server yet."}
            >
              {s.email_available && (
                <Button variant="ghost" size="sm" onClick={() => test("email")} disabled={!!busy}>{spin("test-email")} Send test</Button>
              )}
              <Toggle label="Email alerts" checked={s.email_enabled} disabled={!!busy || !s.email_available} onChange={(v) => update({ email_enabled: v }, "email")} />
            </Row>
            <Row
              icon={<Send className="h-4 w-4" />}
              title="Telegram"
              desc={
                !s.telegram_available
                  ? "Telegram is not set up on this server yet."
                  : s.telegram_linked
                    ? <span className="flex items-center gap-1 text-bull"><CheckCircle2 className="h-3.5 w-3.5" /> Connected</span>
                    : link
                      ? <>Press <b>Start</b> in the Telegram chat that just opened (<a href={link.url} target="_blank" rel="noopener noreferrer" className="text-brand">open it again</a>). The link works for {link.expires_in_minutes} minutes.</>
                      : "Get alerts as Telegram messages."
              }
            >
              {s.telegram_available &&
                (s.telegram_linked ? (
                  <>
                    <Button variant="ghost" size="sm" onClick={() => test("telegram")} disabled={!!busy}>{spin("test-telegram")} Send test</Button>
                    <Button variant="ghost" size="icon" onClick={disconnectTelegram} disabled={!!busy} aria-label="Disconnect Telegram"><Unlink className="h-3.5 w-3.5" /></Button>
                    <Toggle label="Telegram alerts" checked={s.telegram_enabled} disabled={!!busy} onChange={(v) => update({ telegram_enabled: v }, "telegram")} />
                  </>
                ) : (
                  <Button variant="outline" size="sm" onClick={connectTelegram} disabled={!!busy}>{spin("tg")} Connect</Button>
                ))}
            </Row>
          </Card>

          <Card className="px-4">
            <h3 className="pt-4 font-semibold">Preferences</h3>
            <Row icon={<Clock className="h-4 w-4" />} title="Quiet period after an alert" desc="The same alert will not fire again for this long, so a price bouncing around a level does not flood you.">
              <select
                aria-label="Cooldown"
                value={s.cooldown_minutes}
                disabled={!!busy}
                onChange={(e) => update({ cooldown_minutes: Number(e.target.value) }, "cooldown")}
                className="h-9 rounded-md border border-border bg-canvas px-2 text-sm"
              >
                {!COOLDOWNS.some(([m]) => m === s.cooldown_minutes) && <option value={s.cooldown_minutes}>{s.cooldown_minutes} minutes</option>}
                {COOLDOWNS.map(([m, l]) => <option key={m} value={m}>{l}</option>)}
              </select>
            </Row>
            <Row icon={<Globe className="h-4 w-4" />} title="Timezone" desc={<>Times are shown in this zone. Now: {fmtTime(new Date().toISOString(), s.timezone)}</>}>
              <select
                aria-label="Timezone"
                value={s.timezone}
                disabled={!!busy}
                onChange={(e) => update({ timezone: e.target.value }, "tz")}
                className="h-9 max-w-56 rounded-md border border-border bg-canvas px-2 text-sm"
              >
                {!zones.includes(s.timezone) && <option value={s.timezone}>{s.timezone}</option>}
                {zones.map((z) => <option key={z} value={z}>{z}</option>)}
              </select>
            </Row>
            <Row icon={<Mail className="h-4 w-4" />} title="Account" desc={s.email}>
              <span />
            </Row>
          </Card>
        </div>
      )}
      {msg && <p role="status" className={`mt-4 text-sm ${msg.ok ? "text-bull" : "text-bear"}`}>{msg.text}</p>}
    </>
  );
}
