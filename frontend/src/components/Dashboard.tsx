"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowDownLeft,
  ArrowUpRight,
  BadgeCheck,
  ChevronDown,
  ClipboardPaste,
  FileSpreadsheet,
  Lightbulb,
  Loader2,
  Mail,
  MessageSquareText,
  PiggyBank,
  Plus,
  Repeat,
  Search,
  SendHorizontal,
  ShieldCheck,
  Sparkles,
  TrendingDown,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import {
  AnalyticsSummary,
  Bucket,
  CategoryOption,
  CoachAnswer,
  CoachInsight,
  InsightsResponse,
  Me,
  TransactionRecord,
  formatINR,
  formatLakh,
  kharchaApi,
} from "@/lib/api";
import { MonthPoint, RingMeter, SpendTrendChart, SplitBar, monthLabel } from "@/components/charts";
import { AccountMenu, NotificationsBell } from "@/components/AccountMenus";

const TOOL_LABELS: Record<string, string> = {
  get_month_summary: "month summary",
  get_transactions: "transactions",
  compare_months: "month comparison",
  get_recurring: "recurring charges",
  sip_future_value: "SIP projection",
  calculate: "calculation",
};

function stepLabel(step: { tool: string; input: Record<string, unknown> }): string {
  const base = TOOL_LABELS[step.tool] ?? step.tool;
  const detail = [step.input.category, step.input.merchant, step.input.month, step.input.expression]
    .filter((v) => typeof v === "string" && v)
    .join(", ");
  return detail ? `${base} (${detail})` : base;
}

const BUCKET_PILL: Record<Bucket, string> = {
  needs: "bg-blue-50 text-blue-700 ring-blue-200",
  wants: "bg-teal-50 text-teal-700 ring-teal-200",
  avoidable: "bg-orange-50 text-orange-700 ring-orange-200",
  income: "bg-emerald-50 text-emerald-700 ring-emerald-200",
  transfer: "bg-zinc-100 text-zinc-700 ring-zinc-200",
};

const INSIGHT_STYLE: Record<CoachInsight["severity"], { icon: React.ElementType; tile: string; label: string }> = {
  warning: { icon: AlertTriangle, tile: "bg-amber-100 text-amber-700", label: "Watch" },
  opportunity: { icon: TrendingUp, tile: "bg-emerald-100 text-emerald-700", label: "Opportunity" },
  positive: { icon: BadgeCheck, tile: "bg-teal-100 text-teal-700", label: "On track" },
  info: { icon: Lightbulb, tile: "bg-zinc-100 text-zinc-600", label: "Info" },
};

const QUICK_PROMPTS = [
  "What if I SIP my food delivery spend?",
  "What spiked vs my 3-month average?",
  "Summarize my subscriptions",
  "How is my savings rate?",
];

const SAMPLE_ALERTS = `Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-01:20:15:32. Not You? Call 18002586161

Sent Rs.250.00 From HDFC Bank A/C *4821 To ZOMATO On 01/12/26 Ref 433512345678

Your OTP for transaction is 482913. Do not share it with anyone.`;

const MERCHANT_TINTS = [
  "bg-zinc-100 text-zinc-700",
  "bg-stone-100 text-stone-700",
  "bg-slate-100 text-slate-700",
  "bg-neutral-100 text-neutral-700",
];

function initials(name: string | null): string {
  if (!name) return "?";
  const clean = name.replace(/@.*/, "").replace(/[^A-Za-z0-9 ]+/g, " ").trim();
  const parts = clean.split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "?") + (parts[1]?.[0] ?? "")).toUpperCase();
}

function prettyMerchant(name: string | null): string {
  if (!name) return "Unknown merchant";
  if (name.includes("@")) return name;
  return name
    .toLowerCase()
    .replace(/\b([a-z])/g, (m) => m.toUpperCase())
    .replace(/\b(Upi|Neft|Imps|Rtgs|Ltd|Pvt|Sip|Emi)\b/g, (m) => m.toUpperCase());
}

function dayLabel(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });
}

interface ChatTurn {
  question: string;
  answer?: CoachAnswer;
  pending?: boolean;
}

interface DashboardProps {
  me: Me;
  onMeChange: (me: Me) => void;
  refreshMe: () => Promise<void>;
  onSignOut: () => void;
}

export default function Dashboard({ me, onMeChange, refreshMe, onSignOut }: DashboardProps) {
  const [selectedMonth, setSelectedMonth] = useState<string>("");
  const [insightsData, setInsightsData] = useState<InsightsResponse | null>(null);
  const [trend, setTrend] = useState<MonthPoint[]>([]);
  const [transactions, setTransactions] = useState<TransactionRecord[]>([]);
  const [categories, setCategories] = useState<CategoryOption[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const [question, setQuestion] = useState<string>("");
  const [chat, setChat] = useState<ChatTurn[]>([]);
  const chatEndRef = useRef<HTMLDivElement>(null);

  const [ingestOpen, setIngestOpen] = useState<boolean>(false);
  const [ingestTab, setIngestTab] = useState<"paste" | "csv">("paste");
  const [pasteText, setPasteText] = useState<string>("");
  const [ingesting, setIngesting] = useState<boolean>(false);
  const [seeding, setSeeding] = useState<boolean>(false);

  const showToast = (msg: string) => {
    setToast(msg);
    setTimeout(() => setToast((prev) => (prev === msg ? null : prev)), 4500);
  };

  const loadData = useCallback(
    async (monthOverride?: string) => {
      setLoading(true);
      setError(null);
      try {
        const targetMonth = monthOverride ?? selectedMonth;
        const [cats, ins] = await Promise.all([
          categories.length ? Promise.resolve(categories) : kharchaApi.getCategories(),
          kharchaApi.getInsights(targetMonth || undefined),
        ]);
        if (!categories.length) setCategories(cats);
        setInsightsData(ins);
        const activeMonth = targetMonth || ins.month;
        if (!selectedMonth && activeMonth) setSelectedMonth(activeMonth);

        const months = [...ins.analytics.available_months].slice(0, 6).reverse();
        const [txns, monthly] = await Promise.all([
          kharchaApi.getTransactions({
            month: activeMonth && activeMonth !== "all" ? activeMonth : undefined,
            category: categoryFilter || undefined,
            q: searchQuery || undefined,
          }),
          Promise.all(
            months.map((m) =>
              m === ins.analytics.month ? Promise.resolve(ins.analytics) : kharchaApi.getAnalytics(m)
            )
          ),
        ]);
        setTransactions(txns);
        setTrend(
          monthly.map((a: AnalyticsSummary) => ({
            month: a.month,
            needs: a.bucket_split.needs,
            wants: a.bucket_split.wants,
            avoidable: a.bucket_split.avoidable,
            income: a.income,
          }))
        );
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not reach Kharcha backend API");
      } finally {
        setLoading(false);
      }
    },
    [categories, categoryFilter, searchQuery, selectedMonth]
  );

  useEffect(() => {
    const t = setTimeout(() => loadData(), searchQuery ? 250 : 0);
    return () => clearTimeout(t);
  }, [loadData, searchQuery]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [chat]);

  const handleSeedDemo = async () => {
    setSeeding(true);
    try {
      const res = await kharchaApi.seedDemo(false);
      showToast(`Loaded demo data: ${res.created} transactions, ${res.deduped} duplicates merged.`);
      setSelectedMonth("");
      await Promise.all([loadData(""), refreshMe()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to load demo data");
    } finally {
      setSeeding(false);
    }
  };

  const [syncing, setSyncing] = useState<boolean>(false);

  const handleConnectGmail = async () => {
    try {
      const { url } = await kharchaApi.gmailConnectUrl();
      window.location.href = url;
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Couldn't start Gmail connection");
    }
  };

  const runSync = useCallback(
    async (force: boolean) => {
      setSyncing(true);
      try {
        const res = await kharchaApi.sync(force);
        if (res.gmail) {
          if (force || res.gmail.created > 0) showToast(res.gmail.message);
          if (res.gmail.created > 0) {
            setSelectedMonth("");
            await loadData("");
          }
        }
        if (res.gmail || res.watcher) await refreshMe();
      } catch (err) {
        if (force) showToast(err instanceof Error ? err.message : "Gmail sync failed");
      } finally {
        setSyncing(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [refreshMe]
  );

  const handleGmailButton = () => (me.gmail_connected ? runSync(true) : handleConnectGmail());

  // Sync on open (the server skips it if it synced in the last couple of minutes) + one-off flash messages.
  const syncedOnOpen = useRef(false);
  useEffect(() => {
    const flash = sessionStorage.getItem("kharcha.flash");
    const flashError = sessionStorage.getItem("kharcha.flashError");
    sessionStorage.removeItem("kharcha.flash");
    sessionStorage.removeItem("kharcha.flashError");
    if (flashError) showToast(flashError);
    if (syncedOnOpen.current || !me.gmail_connected) return;
    syncedOnOpen.current = true;
    if (flash === "gmail-connected") showToast("Gmail connected. Looking for bank alerts…");
    runSync(flash === "gmail-connected");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [me.gmail_connected]);

  const handleFixTag = async (txnId: number, newCategory: string) => {
    try {
      const updated = await kharchaApi.updateCategory(txnId, newCategory);
      showToast(`${prettyMerchant(updated.merchant)} is now ${newCategory}. Future alerts will follow.`);
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to update category");
    }
  };

  const handleAskCoach = async (promptText?: string) => {
    const q = (promptText ?? question).trim();
    if (!q) return;
    setQuestion("");
    setChat((c) => [...c, { question: q, pending: true }]);
    try {
      const ans = await kharchaApi.askCoach(q, selectedMonth && selectedMonth !== "all" ? selectedMonth : undefined);
      setChat((c) => c.map((t, i) => (i === c.length - 1 ? { question: q, answer: ans } : t)));
    } catch (err) {
      setChat((c) => c.slice(0, -1));
      showToast(err instanceof Error ? err.message : "Coach request failed");
    }
  };

  const handlePasteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pasteText.trim()) return;
    setIngesting(true);
    try {
      const res = await kharchaApi.ingestPaste(pasteText);
      showToast(`Read ${res.total} alerts: ${res.created} added, ${res.deduped} duplicates, ${res.ignored} skipped.`);
      setPasteText("");
      setIngestOpen(false);
      setSelectedMonth("");
      await Promise.all([loadData(""), refreshMe()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Paste ingest failed");
    } finally {
      setIngesting(false);
    }
  };

  const handleCsvUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;
    setIngesting(true);
    try {
      const res = await kharchaApi.ingestCsv(file);
      showToast(`Imported ${res.total} rows: ${res.created} added, ${res.deduped} duplicates.`);
      setIngestOpen(false);
      setSelectedMonth("");
      await Promise.all([loadData(""), refreshMe()]);
    } catch (err) {
      showToast(err instanceof Error ? err.message : "CSV upload failed");
    } finally {
      setIngesting(false);
      e.target.value = "";
    }
  };

  const analytics = insightsData?.analytics;
  const hasData = !!analytics && (analytics.txn_count > 0 || analytics.available_months.length > 0);
  const isAllMonths = selectedMonth === "all";

  const prevSpend = useMemo(() => {
    if (!analytics || isAllMonths) return null;
    const idx = trend.findIndex((p) => p.month === analytics.month);
    if (idx <= 0) return null;
    const p = trend[idx - 1];
    return p.needs + p.wants + p.avoidable;
  }, [trend, analytics, isAllMonths]);

  const spendDeltaPct =
    analytics && prevSpend ? Math.round(((analytics.total_spend - prevSpend) / prevSpend) * 100) : null;

  const groupedTxns = useMemo(() => {
    const groups: { day: string; items: TransactionRecord[] }[] = [];
    for (const t of transactions) {
      const day = t.occurred_at.slice(0, 10);
      const last = groups[groups.length - 1];
      if (last && last.day === day) last.items.push(t);
      else groups.push({ day, items: [t] });
    }
    return groups;
  }, [transactions]);

  const maxCatAmt = analytics?.categories.reduce((m, c) => Math.max(m, c.amount), 0) || 1;
  const topSip = analytics?.sip_opportunities[0];

  return (
    <div className="min-h-screen bg-[#f7f7f5] text-zinc-900">
      {/* Header */}
      <header className="sticky top-0 z-30 border-b border-zinc-200/70 bg-[#f7f7f5]/85 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-500 to-emerald-700 text-base font-bold text-white shadow-sm shadow-emerald-900/20">
              ₹
            </div>
            <div className="leading-tight">
              <p className="text-[15px] font-semibold tracking-tight">Kharcha</p>
              <p className="hidden text-[11px] text-zinc-500 sm:block">Your money, explained</p>
            </div>
          </div>

          {hasData && analytics && (
            <nav className="hidden items-center gap-1 rounded-full border border-zinc-200 bg-white p-1 shadow-sm md:flex">
              {[...analytics.available_months].slice(0, 6).reverse().map((m) => (
                <button
                  key={m}
                  onClick={() => setSelectedMonth(m)}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                    selectedMonth === m ? "bg-zinc-900 text-white shadow-sm" : "text-zinc-600 hover:bg-zinc-100"
                  }`}
                >
                  {monthLabel(m)}
                </button>
              ))}
              <button
                onClick={() => setSelectedMonth("all")}
                className={`rounded-full px-3 py-1 text-xs font-medium transition ${
                  isAllMonths ? "bg-zinc-900 text-white shadow-sm" : "text-zinc-600 hover:bg-zinc-100"
                }`}
              >
                All
              </button>
            </nav>
          )}

          <div className="flex items-center gap-2">
            {hasData && analytics && (
              <div className="relative md:hidden">
                <select
                  aria-label="Select month"
                  value={selectedMonth}
                  onChange={(e) => setSelectedMonth(e.target.value)}
                  className="appearance-none rounded-full border border-zinc-200 bg-white py-1.5 pl-3 pr-7 text-xs font-medium shadow-sm"
                >
                  {analytics.available_months.map((m) => (
                    <option key={m} value={m}>
                      {monthLabel(m, "long")}
                    </option>
                  ))}
                  <option value="all">All months</option>
                </select>
                <ChevronDown className="pointer-events-none absolute right-2 top-2 h-3.5 w-3.5 text-zinc-400" />
              </div>
            )}
            <button
              onClick={handleGmailButton}
              disabled={syncing}
              title={me.gmail_connected ? "Check Gmail for new bank alerts" : "Connect Gmail (read-only)"}
              className="inline-flex items-center gap-1.5 rounded-full border border-zinc-200 bg-white px-3 py-1.5 text-xs font-medium text-zinc-700 shadow-sm transition hover:bg-zinc-50 disabled:opacity-70"
            >
              {syncing ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Mail className="h-3.5 w-3.5" />}
              <span className="hidden sm:inline">{me.gmail_connected ? (syncing ? "Syncing" : "Sync") : "Connect Gmail"}</span>
            </button>
            <button
              onClick={() => setIngestOpen(true)}
              className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-full bg-zinc-900 px-3.5 py-1.5 text-xs font-medium text-white shadow-sm transition hover:bg-zinc-800"
            >
              <Plus className="h-3.5 w-3.5" />
              <span className="sm:hidden">Add</span>
              <span className="hidden sm:inline">Add alerts</span>
            </button>
            <NotificationsBell
              unread={me.unread_notifications}
              onRead={() => onMeChange({ ...me, unread_notifications: 0 })}
            />
            <AccountMenu
              me={me}
              onMeChange={onMeChange}
              onSignOut={onSignOut}
              onConnectGmail={handleConnectGmail}
              onDataChanged={() => {
                setChat([]);
                setSelectedMonth("");
                loadData("");
                refreshMe();
              }}
              notify={showToast}
            />
          </div>
        </div>
      </header>

      {toast && (
        <div className="fixed bottom-5 left-1/2 z-50 flex -translate-x-1/2 items-center gap-2 rounded-full bg-zinc-900 px-4 py-2.5 text-sm text-white shadow-xl">
          <BadgeCheck className="h-4 w-4 text-emerald-400" />
          {toast}
        </div>
      )}

      <main className="mx-auto max-w-7xl space-y-5 px-4 py-6 sm:px-6">
        {error && (
          <div className="flex items-start gap-3 rounded-2xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <div>
              <p className="font-medium">Something went wrong loading your data</p>
              <p className="mt-0.5 text-rose-700">{error}</p>
            </div>
          </div>
        )}

        {loading && !insightsData && !error && <SkeletonDashboard />}

        {!loading && analytics && !hasData && (
          <EmptyState
            seeding={seeding}
            onSeed={handleSeedDemo}
            onIngest={() => setIngestOpen(true)}
            onConnectGmail={me.gmail_connected ? undefined : handleConnectGmail}
          />
        )}

        {hasData && analytics && (
          <>
            {/* Hero */}
            <section className="grid grid-cols-1 gap-5 lg:grid-cols-12">
              <div className="rounded-3xl border border-zinc-200/70 bg-white p-6 shadow-sm lg:col-span-8">
                <div className="flex flex-wrap items-start justify-between gap-4">
                  <div>
                    <p className="text-sm font-medium text-zinc-500">
                      {isAllMonths ? "All time" : monthLabel(analytics.month, "long")} · spent
                    </p>
                    <p className="mt-1 text-4xl font-semibold tracking-tight tabular-nums sm:text-5xl">
                      {formatINR(analytics.total_spend)}
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                      {spendDeltaPct !== null && (
                        <span
                          className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 font-medium ${
                            spendDeltaPct > 0 ? "bg-orange-50 text-orange-700" : "bg-emerald-50 text-emerald-700"
                          }`}
                        >
                          {spendDeltaPct > 0 ? <TrendingUp className="h-3 w-3" /> : <TrendingDown className="h-3 w-3" />}
                          {spendDeltaPct > 0 ? "+" : ""}
                          {spendDeltaPct}% vs last month
                        </span>
                      )}
                      <span className="text-zinc-500">
                        {analytics.txn_count} transactions · investments of {formatINR(analytics.investments)} not
                        counted as spend
                      </span>
                    </div>
                  </div>
                </div>

                {trend.length > 1 && !isAllMonths ? (
                  <div className="mt-8">
                    <SpendTrendChart points={trend} selected={analytics.month} onSelect={setSelectedMonth} />
                  </div>
                ) : null}

                <div className="mt-6 border-t border-zinc-100 pt-5">
                  <SplitBar
                    needs={analytics.bucket_split.needs}
                    wants={analytics.bucket_split.wants}
                    avoidable={analytics.bucket_split.avoidable}
                  />
                </div>
              </div>

              <div className="flex flex-col gap-5 lg:col-span-4">
                <div className="relative overflow-hidden rounded-3xl bg-gradient-to-br from-emerald-800 via-emerald-900 to-zinc-900 p-6 text-white shadow-lg shadow-emerald-950/20">
                  <div className="pointer-events-none absolute -right-10 -top-10 h-40 w-40 rounded-full bg-emerald-400/20 blur-2xl" />
                  <div className="relative flex items-center justify-between gap-4">
                    <div>
                      <p className="text-sm text-emerald-100/80">Net savings</p>
                      <p className="mt-1 text-3xl font-semibold tracking-tight tabular-nums">
                        {formatINR(analytics.net_savings)}
                      </p>
                      <p className="mt-1 text-xs text-emerald-100/70">
                        from {formatINR(analytics.income)} income
                      </p>
                    </div>
                    <RingMeter pct={analytics.savings_rate_pct} />
                  </div>
                  <div className="relative mt-5 grid grid-cols-2 gap-3">
                    <div className="rounded-2xl bg-white/10 p-3 backdrop-blur">
                      <p className="text-[11px] text-emerald-100/70">Invested</p>
                      <p className="mt-0.5 text-sm font-semibold tabular-nums">{formatINR(analytics.investments)}</p>
                    </div>
                    <div className="rounded-2xl bg-white/10 p-3 backdrop-blur">
                      <p className="text-[11px] text-emerald-100/70">Avoidable</p>
                      <p className="mt-0.5 text-sm font-semibold tabular-nums">
                        {formatINR(analytics.bucket_split.avoidable)}
                      </p>
                    </div>
                  </div>
                </div>

                {topSip && (
                  <div className="flex-1 rounded-3xl border border-zinc-200/70 bg-white p-6 shadow-sm">
                    <div className="flex items-center gap-2 text-sm font-medium text-zinc-500">
                      <PiggyBank className="h-4 w-4 text-emerald-600" />
                      If you invested it instead
                    </div>
                    <p className="mt-3 text-sm text-zinc-600">
                      {topSip.label}: <span className="font-semibold text-zinc-900">{formatINR(topSip.monthly_amount)}/mo</span>
                    </p>
                    <div className="mt-3 grid grid-cols-2 gap-3">
                      <div className="rounded-2xl bg-zinc-50 p-3">
                        <p className="text-[11px] text-zinc-500">In 5 years</p>
                        <p className="mt-0.5 text-lg font-semibold tabular-nums">{formatLakh(topSip.fv_5yr)}</p>
                      </div>
                      <div className="rounded-2xl bg-emerald-50 p-3">
                        <p className="text-[11px] text-emerald-700">In 10 years</p>
                        <p className="mt-0.5 text-lg font-semibold tabular-nums text-emerald-800">
                          {formatLakh(topSip.fv_10yr)}
                        </p>
                      </div>
                    </div>
                    <p className="mt-3 text-[11px] text-zinc-400">{topSip.assumption}</p>
                  </div>
                )}
              </div>
            </section>

            {/* Insights + Coach */}
            <section className="grid grid-cols-1 items-start gap-5 lg:grid-cols-12">
              <div className="lg:col-span-7">
                <div className="mb-3 flex items-center justify-between">
                  <h2 className="flex items-center gap-2 text-base font-semibold">
                    <Sparkles className="h-4 w-4 text-emerald-600" />
                    What stands out
                  </h2>
                  <span className="hidden items-center gap-1 rounded-full bg-white px-2.5 py-1 text-[11px] font-medium text-zinc-500 ring-1 ring-zinc-200 sm:inline-flex">
                    <ShieldCheck className="h-3 w-3 text-emerald-600" />
                    Numbers computed, not generated
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  {insightsData?.insights.map((ins, i, arr) => {
                    const style = INSIGHT_STYLE[ins.severity] ?? INSIGHT_STYLE.info;
                    const Icon = style.icon;
                    return (
                      <article
                        key={ins.id}
                        className={`group rounded-2xl border border-zinc-200/70 bg-white p-4 shadow-sm transition hover:-translate-y-0.5 hover:shadow-md ${
                          i === 0 || (i === arr.length - 1 && arr.length % 2 === 0) ? "sm:col-span-2" : ""
                        }`}
                      >
                        <div className="flex items-center gap-2.5">
                          <span className={`flex h-8 w-8 items-center justify-center rounded-xl ${style.tile}`}>
                            <Icon className="h-4 w-4" />
                          </span>
                          <div className="min-w-0">
                            <p className="text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
                              {style.label}
                            </p>
                            <p className="truncate text-xs font-medium text-zinc-500">{ins.title.replace("->", "→")}</p>
                          </div>
                        </div>
                        <p className="mt-3 text-[15px] font-semibold leading-snug text-zinc-900">{ins.headline}</p>
                        <p className="mt-1 text-sm leading-relaxed text-zinc-600">{ins.detail}</p>
                        {ins.assumption && <p className="mt-2 text-[11px] text-zinc-400">Assumes {ins.assumption}</p>}
                      </article>
                    );
                  })}
                </div>
              </div>

              <div className="flex max-h-[640px] flex-col rounded-3xl border border-zinc-200/70 bg-white shadow-sm lg:sticky lg:top-20 lg:col-span-5">
                <div className="border-b border-zinc-100 p-5">
                  <h2 className="flex items-center gap-2 text-base font-semibold">
                    <MessageSquareText className="h-4 w-4 text-emerald-600" />
                    Ask your coach
                  </h2>
                  <p className="mt-0.5 text-xs text-zinc-500">
                    Every figure in an answer is checked against your actual numbers.
                  </p>
                </div>

                <div className="min-h-[180px] flex-1 space-y-4 overflow-y-auto p-5">
                  {chat.length === 0 ? (
                    <div className="flex flex-wrap gap-2">
                      {QUICK_PROMPTS.map((qp) => (
                        <button
                          key={qp}
                          type="button"
                          onClick={() => handleAskCoach(qp)}
                          className="rounded-full border border-zinc-200 bg-zinc-50 px-3 py-1.5 text-xs text-zinc-700 transition hover:border-emerald-300 hover:bg-emerald-50 hover:text-emerald-800"
                        >
                          {qp}
                        </button>
                      ))}
                    </div>
                  ) : (
                    chat.map((turn, i) => (
                      <div key={i} className="space-y-2">
                        <div className="flex justify-end">
                          <p className="max-w-[85%] rounded-2xl rounded-br-md bg-zinc-900 px-3.5 py-2 text-sm text-white">
                            {turn.question}
                          </p>
                        </div>
                        <div className="flex justify-start">
                          <div className="max-w-[90%] rounded-2xl rounded-bl-md bg-zinc-100 px-3.5 py-2.5 text-sm leading-relaxed text-zinc-800">
                            {turn.pending ? (
                              <span className="inline-flex items-center gap-2 text-zinc-500">
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                Crunching your numbers…
                              </span>
                            ) : (
                              <>
                                {turn.answer?.answer}
                                {turn.answer?.mode === "agent" && turn.answer.steps.length > 0 && (
                                  <span className="mt-2 block text-[11px] leading-relaxed text-zinc-500">
                                    Looked up: {turn.answer.steps.filter((st) => st.ok).map(stepLabel).join(" · ")}
                                  </span>
                                )}
                                {turn.answer?.grounded && (
                                  <span className="mt-1.5 flex items-center gap-1 text-[11px] text-emerald-700">
                                    <ShieldCheck className="h-3 w-3" />
                                    {turn.answer?.mode === "agent" ? "Every number checked against your data" : "Verified against your data"}
                                  </span>
                                )}
                              </>
                            )}
                          </div>
                        </div>
                      </div>
                    ))
                  )}
                  <div ref={chatEndRef} />
                </div>

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleAskCoach();
                  }}
                  className="border-t border-zinc-100 p-3"
                >
                  {chat.length > 0 && (
                    <div className="mb-2 flex gap-1.5 overflow-x-auto pb-1">
                      {QUICK_PROMPTS.map((qp) => (
                        <button
                          key={qp}
                          type="button"
                          onClick={() => handleAskCoach(qp)}
                          className="shrink-0 rounded-full border border-zinc-200 px-2.5 py-1 text-[11px] text-zinc-600 hover:bg-zinc-50"
                        >
                          {qp}
                        </button>
                      ))}
                    </div>
                  )}
                  <div className="flex items-center gap-2 rounded-2xl border border-zinc-200 bg-zinc-50 p-1.5 pl-3.5 focus-within:border-emerald-400 focus-within:bg-white">
                    <input
                      type="text"
                      value={question}
                      onChange={(e) => setQuestion(e.target.value)}
                      placeholder="Ask about delivery, SIPs, spikes…"
                      className="flex-1 bg-transparent text-sm outline-none placeholder:text-zinc-400"
                    />
                    <button
                      type="submit"
                      aria-label="Ask"
                      disabled={!question.trim()}
                      className="flex h-8 w-8 items-center justify-center rounded-xl bg-emerald-600 text-white transition hover:bg-emerald-700 disabled:bg-zinc-300"
                    >
                      <SendHorizontal className="h-4 w-4" />
                    </button>
                  </div>
                </form>
              </div>
            </section>

            {/* Categories + Recurring */}
            <section className="grid grid-cols-1 items-start gap-5 lg:grid-cols-12">
              <div className="rounded-3xl border border-zinc-200/70 bg-white p-6 shadow-sm lg:col-span-7">
                <div className="flex items-center justify-between">
                  <h2 className="text-base font-semibold">Where it went</h2>
                  {categoryFilter ? (
                    <button
                      onClick={() => setCategoryFilter("")}
                      className="inline-flex items-center gap-1 rounded-full bg-zinc-900 px-2.5 py-1 text-[11px] font-medium text-white"
                    >
                      {categoryFilter}
                      <X className="h-3 w-3" />
                    </button>
                  ) : (
                    <span className="text-[11px] text-zinc-400">Click a category to filter</span>
                  )}
                </div>
                <div className="mt-4 space-y-1">
                  {analytics.categories.map((cat) => {
                    const widthPct = Math.max(2, (cat.amount / maxCatAmt) * 100);
                    const delta = cat.delta_vs_avg_pct;
                    const active = categoryFilter === cat.category;
                    return (
                      <button
                        key={cat.category}
                        type="button"
                        onClick={() => setCategoryFilter((prev) => (prev === cat.category ? "" : cat.category))}
                        className={`block w-full rounded-xl px-3 py-2.5 text-left transition ${
                          active ? "bg-zinc-100" : "hover:bg-zinc-50"
                        }`}
                      >
                        <div className="flex items-center justify-between gap-3 text-sm">
                          <div className="flex min-w-0 items-center gap-2">
                            <span className="truncate font-medium text-zinc-800">{cat.category}</span>
                            <span
                              className={`rounded-full px-1.5 py-px text-[10px] font-medium capitalize ring-1 ring-inset ${BUCKET_PILL[cat.bucket]}`}
                            >
                              {cat.bucket}
                            </span>
                          </div>
                          <div className="flex shrink-0 items-center gap-2.5">
                            {delta !== null && Math.abs(delta) >= 15 && (
                              <span
                                className={`inline-flex items-center gap-0.5 text-[11px] font-medium tabular-nums ${
                                  delta > 0 ? "text-orange-700" : "text-emerald-700"
                                }`}
                              >
                                {delta > 0 ? <ArrowUpRight className="h-3 w-3" /> : <ArrowDownLeft className="h-3 w-3" />}
                                {Math.abs(Math.round(delta))}%
                              </span>
                            )}
                            <span className="w-20 text-right font-semibold tabular-nums">{formatINR(cat.amount)}</span>
                          </div>
                        </div>
                        <div className="mt-2 h-1.5 w-full rounded-full bg-zinc-100">
                          <div
                            style={{ width: `${widthPct}%` }}
                            className="h-1.5 rounded-full bg-zinc-800 transition-all duration-500"
                          />
                        </div>
                      </button>
                    );
                  })}
                </div>
                <p className="mt-3 px-3 text-[11px] text-zinc-400">Arrows compare with your average of previous months.</p>
              </div>

              <div className="space-y-5 lg:col-span-5">
                <div className="rounded-3xl border border-zinc-200/70 bg-white p-6 shadow-sm">
                  <div className="flex items-center justify-between">
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <Repeat className="h-4 w-4 text-zinc-400" />
                      Recurring
                    </h2>
                    {analytics.recurring.length > 0 && (
                      <span className="text-xs tabular-nums text-zinc-500">
                        {formatLakh(analytics.recurring.reduce((s, r) => s + r.annual_run_rate, 0))}/yr
                      </span>
                    )}
                  </div>
                  <div className="mt-3 divide-y divide-zinc-100">
                    {analytics.recurring.length === 0 ? (
                      <p className="py-2 text-sm text-zinc-500">Needs at least 2 months of data to spot repeat charges.</p>
                    ) : (
                      analytics.recurring.slice(0, 7).map((item, i) => (
                        <div key={`${item.merchant}-${item.category}`} className="flex items-center gap-3 py-2.5">
                          <span
                            className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold ${
                              MERCHANT_TINTS[i % MERCHANT_TINTS.length]
                            }`}
                          >
                            {initials(item.merchant)}
                          </span>
                          <div className="min-w-0 flex-1">
                            <p className="truncate text-sm font-medium">{prettyMerchant(item.merchant)}</p>
                            <p className="text-[11px] text-zinc-500">
                              {item.category} · seen {item.months_seen} months
                            </p>
                          </div>
                          <div className="text-right tabular-nums">
                            <p className="text-sm font-semibold">{formatINR(item.avg_amount)}</p>
                            <p className="text-[11px] text-zinc-400">{formatLakh(item.annual_run_rate)}/yr</p>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>

                {analytics.sip_opportunities.length > 1 && (
                  <div className="rounded-3xl border border-zinc-200/70 bg-white p-6 shadow-sm">
                    <h2 className="flex items-center gap-2 text-base font-semibold">
                      <PiggyBank className="h-4 w-4 text-zinc-400" />
                      Opportunity cost
                    </h2>
                    <div className="mt-3 space-y-2">
                      {analytics.sip_opportunities.map((opp) => (
                        <div key={opp.label} className="flex items-center justify-between rounded-2xl bg-zinc-50 px-3.5 py-3">
                          <div>
                            <p className="text-sm font-medium">{opp.label}</p>
                            <p className="text-[11px] tabular-nums text-zinc-500">{formatINR(opp.monthly_amount)}/mo</p>
                          </div>
                          <div className="text-right">
                            <p className="text-sm font-semibold tabular-nums text-emerald-700">{formatLakh(opp.fv_10yr)}</p>
                            <p className="text-[11px] text-zinc-400">in 10 yrs</p>
                          </div>
                        </div>
                      ))}
                    </div>
                    <p className="mt-3 text-[11px] text-zinc-400">SIP at 12% p.a., compounded monthly.</p>
                  </div>
                )}
              </div>
            </section>

            {/* Transactions */}
            <section className="rounded-3xl border border-zinc-200/70 bg-white shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-3 p-6 pb-4">
                <div>
                  <h2 className="text-base font-semibold">Transactions</h2>
                  <p className="mt-0.5 text-xs text-zinc-500">
                    Wrong category? Change it. Kharcha remembers the merchant for next time.
                  </p>
                </div>
                <div className="relative w-full sm:w-64">
                  <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-zinc-400" />
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search merchant or ref"
                    className="w-full rounded-full border border-zinc-200 bg-zinc-50 py-2 pl-9 pr-3 text-sm outline-none transition focus:border-emerald-400 focus:bg-white"
                  />
                </div>
              </div>

              {transactions.length === 0 ? (
                <p className="px-6 pb-8 text-sm text-zinc-500">No transactions match.</p>
              ) : (
                <div className="pb-3">
                  {groupedTxns.map((g) => (
                    <div key={g.day}>
                      <p className="sticky top-[57px] z-10 border-y border-zinc-100 bg-zinc-50/95 px-6 py-1.5 text-[11px] font-semibold uppercase tracking-wider text-zinc-500 backdrop-blur">
                        {dayLabel(g.day)}
                      </p>
                      {g.items.map((txn) => (
                        <TxnRow key={txn.id} txn={txn} categories={categories} onFixTag={handleFixTag} />
                      ))}
                    </div>
                  ))}
                </div>
              )}
            </section>

            <footer className="pb-4 pt-2 text-center text-[11px] text-zinc-400">
              Kharcha · regex first, LLM fallback · code computes, LLM explains
            </footer>
          </>
        )}
      </main>

      {ingestOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-zinc-950/40 p-4 backdrop-blur-sm"
          onClick={() => setIngestOpen(false)}
        >
          <div className="w-full max-w-xl rounded-3xl bg-white p-6 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-start justify-between">
              <div>
                <h3 className="text-lg font-semibold">Add transactions</h3>
                <p className="mt-0.5 text-sm text-zinc-500">Paste bank SMS / email alerts, or upload a statement.</p>
              </div>
              <button
                onClick={() => setIngestOpen(false)}
                aria-label="Close"
                className="rounded-full p-1.5 text-zinc-400 hover:bg-zinc-100 hover:text-zinc-700"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <div className="mt-5 grid grid-cols-2 gap-1 rounded-2xl bg-zinc-100 p-1">
              {(
                [
                  ["paste", "Paste alerts", ClipboardPaste],
                  ["csv", "Upload CSV", FileSpreadsheet],
                ] as const
              ).map(([key, label, Icon]) => (
                <button
                  key={key}
                  onClick={() => setIngestTab(key)}
                  className={`inline-flex items-center justify-center gap-2 rounded-xl py-2 text-sm font-medium transition ${
                    ingestTab === key ? "bg-white text-zinc-900 shadow-sm" : "text-zinc-500 hover:text-zinc-700"
                  }`}
                >
                  <Icon className="h-4 w-4" />
                  {label}
                </button>
              ))}
            </div>

            {ingestTab === "paste" ? (
              <form onSubmit={handlePasteSubmit} className="mt-4 space-y-3">
                <textarea
                  rows={7}
                  value={pasteText}
                  onChange={(e) => setPasteText(e.target.value)}
                  placeholder="One alert per line, or separate them with a blank line"
                  className="w-full resize-none rounded-2xl border border-zinc-200 bg-zinc-50 p-3.5 font-mono text-xs leading-relaxed outline-none transition focus:border-emerald-400 focus:bg-white"
                />
                <div className="flex items-center justify-between gap-3">
                  <button
                    type="button"
                    onClick={() => setPasteText(SAMPLE_ALERTS)}
                    className="text-xs font-medium text-emerald-700 hover:underline"
                  >
                    Try sample alerts
                  </button>
                  <button
                    type="submit"
                    disabled={ingesting || !pasteText.trim()}
                    className="inline-flex items-center gap-2 rounded-full bg-zinc-900 px-5 py-2 text-sm font-medium text-white transition hover:bg-zinc-800 disabled:opacity-40"
                  >
                    {ingesting && <Loader2 className="h-4 w-4 animate-spin" />}
                    Extract & tag
                  </button>
                </div>
              </form>
            ) : (
              <label className="mt-4 flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed border-zinc-200 bg-zinc-50 px-6 py-10 text-center transition hover:border-emerald-300 hover:bg-emerald-50/40">
                {ingesting ? (
                  <Loader2 className="h-8 w-8 animate-spin text-emerald-600" />
                ) : (
                  <Upload className="h-8 w-8 text-zinc-400" />
                )}
                <p className="mt-3 text-sm font-medium">Choose a bank statement CSV</p>
                <p className="mt-1 text-xs text-zinc-500">HDFC, ICICI, SBI, Axis and most bank exports work</p>
                <input type="file" accept=".csv,text/csv" onChange={handleCsvUpload} className="hidden" />
              </label>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function TxnRow({
  txn,
  categories,
  onFixTag,
}: {
  txn: TransactionRecord;
  categories: CategoryOption[];
  onFixTag: (id: number, category: string) => void;
}) {
  const credit = txn.direction === "credit";
  return (
    <div className="group flex items-center gap-3 px-6 py-3 transition hover:bg-zinc-50/80">
      <span
        className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
          credit ? "bg-emerald-100 text-emerald-700" : "bg-zinc-100 text-zinc-600"
        }`}
      >
        {initials(txn.merchant)}
      </span>
      <div className="min-w-0 flex-1">
        <p className="truncate text-sm font-medium text-zinc-900">{prettyMerchant(txn.merchant)}</p>
        <p className="mt-0.5 flex flex-wrap items-center gap-x-1.5 text-[11px] text-zinc-400">
          <span className="uppercase">{txn.channel}</span>
          <span>·</span>
          <span>via {txn.sources.join(" + ")}</span>
          {txn.sources.length > 1 && (
            <span className="rounded-full bg-emerald-50 px-1.5 text-emerald-700">merged</span>
          )}
          {txn.ref && <span className="hidden font-mono sm:inline">· {txn.ref}</span>}
        </p>
      </div>
      <div className="relative hidden sm:block">
        <select
          aria-label={`Category for ${txn.merchant || `transaction ${txn.id}`}`}
          value={txn.category}
          onChange={(e) => onFixTag(txn.id, e.target.value)}
          className={`cursor-pointer appearance-none rounded-full py-1 pl-2.5 pr-6 text-[11px] font-medium ring-1 ring-inset outline-none transition hover:brightness-95 ${
            BUCKET_PILL[txn.bucket]
          }`}
        >
          {categories.map((c) => (
            <option key={c.name} value={c.name}>
              {c.name}
            </option>
          ))}
        </select>
        <ChevronDown className="pointer-events-none absolute right-1.5 top-1.5 h-3 w-3 opacity-60" />
      </div>
      {txn.category_source === "user" && (
        <span title="Category remembered from your correction" className="hidden text-emerald-600 sm:block">
          <BadgeCheck className="h-4 w-4" />
        </span>
      )}
      <p
        className={`w-24 shrink-0 text-right text-sm font-semibold tabular-nums ${
          credit ? "text-emerald-700" : "text-zinc-900"
        }`}
      >
        {credit ? "+" : "−"}
        {formatINR(txn.amount)}
      </p>
    </div>
  );
}

function EmptyState({
  seeding,
  onSeed,
  onIngest,
  onConnectGmail,
}: {
  seeding: boolean;
  onSeed: () => void;
  onIngest: () => void;
  onConnectGmail?: () => void;
}) {
  const steps = [
    { icon: Mail, title: "Collect", body: "Bank SMS, Gmail alerts or a statement CSV. Duplicates across sources merge." },
    { icon: Sparkles, title: "Understand", body: "Each alert is parsed and tagged. Fix a tag once and it sticks." },
    { icon: PiggyBank, title: "Act", body: "See spikes, subscriptions and what that spend becomes as a SIP." },
  ];
  return (
    <section className="relative overflow-hidden rounded-3xl bg-gradient-to-br from-emerald-900 via-emerald-950 to-zinc-950 px-6 py-14 text-white shadow-xl sm:px-12">
      <div className="pointer-events-none absolute -right-24 -top-24 h-72 w-72 rounded-full bg-emerald-500/20 blur-3xl" />
      <div className="pointer-events-none absolute -bottom-32 left-10 h-72 w-72 rounded-full bg-teal-400/10 blur-3xl" />
      <div className="relative max-w-2xl">
        <span className="inline-flex items-center gap-1.5 rounded-full bg-white/10 px-3 py-1 text-xs font-medium text-emerald-100 ring-1 ring-white/15">
          <ShieldCheck className="h-3.5 w-3.5" />
          Read-only · private to you
        </span>
        <h1 className="mt-5 text-4xl font-semibold tracking-tight sm:text-5xl">
          Know where every rupee goes.
        </h1>
        <p className="mt-4 max-w-xl text-base leading-relaxed text-emerald-100/80">
          Kharcha reads your bank and UPI alerts, sorts the spending, and coaches you with real numbers, like what
          your food delivery habit would be worth as a 10-year SIP.
        </p>
        <div className="mt-8 flex flex-wrap gap-3">
          {onConnectGmail && (
            <button
              onClick={onConnectGmail}
              className="inline-flex items-center gap-2 rounded-full bg-emerald-400 px-5 py-2.5 text-sm font-semibold text-emerald-950 shadow-lg transition hover:bg-emerald-300"
            >
              <Mail className="h-4 w-4" />
              Connect Gmail
            </button>
          )}
          <button
            onClick={onSeed}
            disabled={seeding}
            className="inline-flex items-center gap-2 rounded-full bg-white px-5 py-2.5 text-sm font-semibold text-zinc-900 shadow-lg transition hover:bg-emerald-50 disabled:opacity-70"
          >
            {seeding ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4 text-emerald-600" />}
            Explore with demo data
          </button>
          <button
            onClick={onIngest}
            className="inline-flex items-center gap-2 rounded-full bg-white/10 px-5 py-2.5 text-sm font-semibold text-white ring-1 ring-white/20 transition hover:bg-white/15"
          >
            <Upload className="h-4 w-4" />
            Add my own alerts
          </button>
        </div>
      </div>
      <div className="relative mt-12 grid grid-cols-1 gap-3 sm:grid-cols-3">
        {steps.map(({ icon: Icon, title, body }, i) => (
          <div key={title} className="rounded-2xl bg-white/[0.06] p-4 ring-1 ring-white/10">
            <div className="flex items-center gap-2">
              <span className="flex h-7 w-7 items-center justify-center rounded-lg bg-white/10">
                <Icon className="h-3.5 w-3.5" />
              </span>
              <span className="text-[11px] font-medium text-emerald-200/70">Step {i + 1}</span>
            </div>
            <p className="mt-3 text-sm font-semibold">{title}</p>
            <p className="mt-1 text-xs leading-relaxed text-emerald-100/70">{body}</p>
          </div>
        ))}
      </div>
    </section>
  );
}

function SkeletonDashboard() {
  return (
    <div className="animate-pulse space-y-5">
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
        <div className="h-96 rounded-3xl bg-zinc-200/60 lg:col-span-8" />
        <div className="h-96 rounded-3xl bg-zinc-200/60 lg:col-span-4" />
      </div>
      <div className="h-64 rounded-3xl bg-zinc-200/60" />
    </div>
  );
}
