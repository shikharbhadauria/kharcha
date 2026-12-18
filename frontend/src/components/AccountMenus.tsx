"use client";

import React, { useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  Bell,
  Check,
  Copy,
  Lightbulb,
  Loader2,
  LogOut,
  Mail,
  MessageSquareText,
  RefreshCw,
  Trash2,
  TrendingUp,
  BadgeCheck,
} from "lucide-react";
import { AppNotification, Me, kharchaApi } from "@/lib/api";

function useClickOutside(ref: React.RefObject<HTMLElement | null>, onOutside: () => void) {
  useEffect(() => {
    const handler = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onOutside();
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [ref, onOutside]);
}

function timeAgo(iso: string): string {
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

const NOTE_ICON: Record<string, { icon: React.ElementType; tile: string }> = {
  warning: { icon: AlertTriangle, tile: "bg-amber-100 text-amber-700" },
  opportunity: { icon: TrendingUp, tile: "bg-emerald-100 text-emerald-700" },
  positive: { icon: BadgeCheck, tile: "bg-teal-100 text-teal-700" },
  info: { icon: Lightbulb, tile: "bg-zinc-100 text-zinc-600" },
};

export function NotificationsBell({ unread, onRead }: { unread: number; onRead: () => void }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<AppNotification[] | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false));

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (next) {
      try {
        setItems(await kharchaApi.notifications());
        if (unread > 0) {
          await kharchaApi.markNotificationsRead();
          onRead();
        }
      } catch {
        setItems([]);
      }
    }
  };

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={toggle}
        aria-label="Notifications"
        className="relative flex h-8 w-8 items-center justify-center rounded-full border border-zinc-200 bg-white text-zinc-600 shadow-sm transition hover:bg-zinc-50"
      >
        <Bell className="h-3.5 w-3.5" />
        {unread > 0 && (
          <span className="absolute -right-1 -top-1 flex h-4 min-w-4 items-center justify-center rounded-full bg-orange-500 px-1 text-[10px] font-semibold text-white">
            {unread}
          </span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 top-10 z-40 w-[min(22rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-xl">
          <div className="border-b border-zinc-100 px-4 py-3">
            <p className="text-sm font-semibold">Alerts from your watcher</p>
            <p className="text-xs text-zinc-500">Checked each time new transactions arrive.</p>
          </div>
          <div className="max-h-96 overflow-y-auto">
            {items === null ? (
              <div className="flex justify-center py-8">
                <Loader2 className="h-4 w-4 animate-spin text-zinc-300" />
              </div>
            ) : items.length === 0 ? (
              <p className="px-4 py-8 text-center text-sm text-zinc-500">Nothing needs your attention.</p>
            ) : (
              items.map((n) => {
                const style = NOTE_ICON[n.severity] ?? NOTE_ICON.info;
                const Icon = style.icon;
                return (
                  <div key={n.id} className="flex gap-3 border-b border-zinc-50 px-4 py-3 last:border-0">
                    <span className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg ${style.tile}`}>
                      <Icon className="h-3.5 w-3.5" />
                    </span>
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-zinc-900">{n.title}</p>
                      <p className="mt-0.5 text-xs leading-relaxed text-zinc-600">{n.body}</p>
                      <p className="mt-1 text-[11px] text-zinc-400">{timeAgo(n.created_at)}</p>
                    </div>
                  </div>
                );
              })
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function AccountMenu({
  me,
  onMeChange,
  onSignOut,
  onConnectGmail,
  onDataChanged,
  notify,
}: {
  me: Me;
  onMeChange: (me: Me) => void;
  onSignOut: () => void;
  onConnectGmail: () => void;
  onDataChanged: () => void;
  notify: (msg: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false));

  const label = me.name || me.email || "Guest";
  const initial = (me.name || me.email || "G").trim().charAt(0).toUpperCase();

  const run = async (key: string, fn: () => Promise<void>) => {
    setBusy(key);
    try {
      await fn();
    } catch (e) {
      notify(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(null);
    }
  };

  const copySms = async () => {
    await navigator.clipboard.writeText(me.sms_forward_url);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen((o) => !o)}
        aria-label="Account"
        className="flex h-8 w-8 items-center justify-center rounded-full bg-emerald-600 text-xs font-semibold text-white shadow-sm ring-2 ring-white transition hover:bg-emerald-700"
      >
        {initial}
      </button>
      {open && (
        <div className="absolute right-0 top-10 z-40 w-[min(22rem,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-zinc-200 bg-white shadow-xl">
          <div className="border-b border-zinc-100 px-4 py-3">
            <p className="truncate text-sm font-semibold">{label}</p>
            <p className="text-xs text-zinc-500">
              {me.is_guest ? "Guest account · saved in this browser" : me.email}
            </p>
          </div>

          <div className="space-y-4 px-4 py-4">
            <section>
              <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-zinc-400">
                <Mail className="h-3 w-3" /> Gmail
              </p>
              {me.gmail_connected ? (
                <div className="mt-2 flex items-center justify-between gap-2">
                  <div className="min-w-0">
                    <p className="truncate text-sm text-zinc-800">{me.gmail_email}</p>
                    <p className="text-[11px] text-zinc-500">
                      {me.gmail_last_sync_at
                        ? `Last checked ${new Date(me.gmail_last_sync_at).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" })}`
                        : "Not synced yet"}
                    </p>
                  </div>
                  <button
                    onClick={() =>
                      run("gmail", async () => {
                        onMeChange(await kharchaApi.disconnectGmail());
                        notify("Gmail disconnected and access revoked.");
                      })
                    }
                    className="shrink-0 rounded-full border border-zinc-200 px-2.5 py-1 text-xs text-zinc-600 hover:bg-zinc-50"
                  >
                    {busy === "gmail" ? <Loader2 className="h-3 w-3 animate-spin" /> : "Disconnect"}
                  </button>
                </div>
              ) : (
                <button
                  onClick={onConnectGmail}
                  className="mt-2 w-full rounded-xl bg-zinc-900 px-3 py-2 text-xs font-semibold text-white hover:bg-zinc-800"
                >
                  Connect Gmail (read-only)
                </button>
              )}
            </section>

            <section>
              <p className="flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-zinc-400">
                <MessageSquareText className="h-3 w-3" /> SMS forwarding link
              </p>
              <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
                Point an SMS-forwarder app (Android) or an iPhone Shortcut at this link to send bank SMS here. Keep it
                private.
              </p>
              <div className="mt-2 flex items-center gap-1.5">
                <code className="min-w-0 flex-1 truncate rounded-lg bg-zinc-50 px-2 py-1.5 font-mono text-[11px] text-zinc-700 ring-1 ring-zinc-200">
                  {me.sms_forward_url}
                </code>
                <button onClick={copySms} aria-label="Copy link" className="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100">
                  {copied ? <Check className="h-3.5 w-3.5 text-emerald-600" /> : <Copy className="h-3.5 w-3.5" />}
                </button>
                <button
                  onClick={() =>
                    run("rotate", async () => {
                      onMeChange(await kharchaApi.rotateSmsToken());
                      notify("New link created. The old one stopped working.");
                    })
                  }
                  aria-label="Make a new link"
                  title="Make a new link (the old one stops working)"
                  className="rounded-lg p-1.5 text-zinc-500 hover:bg-zinc-100"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${busy === "rotate" ? "animate-spin" : ""}`} />
                </button>
              </div>
            </section>
          </div>

          <div className="border-t border-zinc-100 p-2">
            <button
              onClick={() => {
                if (!confirm("Remove all your transactions, tags and alerts? Your account stays.")) return;
                run("clear", async () => {
                  await kharchaApi.clearData();
                  notify("All your data was removed.");
                  setOpen(false);
                  onDataChanged();
                });
              }}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm text-zinc-700 hover:bg-zinc-50"
            >
              <Trash2 className="h-3.5 w-3.5 text-zinc-400" /> Clear my data
            </button>
            <button
              onClick={() => {
                if (!confirm("Delete your account and everything in it? Gmail access will be revoked. This can't be undone."))
                  return;
                run("delete", async () => {
                  await kharchaApi.deleteAccount();
                  onSignOut();
                });
              }}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm text-rose-600 hover:bg-rose-50"
            >
              <Trash2 className="h-3.5 w-3.5" /> Delete account
            </button>
            <button
              onClick={() => {
                if (me.is_guest && !confirm("Guest data can't be recovered after you sign out. Sign out anyway?")) return;
                onSignOut();
              }}
              className="flex w-full items-center gap-2 rounded-lg px-2.5 py-2 text-left text-sm text-zinc-700 hover:bg-zinc-50"
            >
              <LogOut className="h-3.5 w-3.5 text-zinc-400" /> Sign out
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
