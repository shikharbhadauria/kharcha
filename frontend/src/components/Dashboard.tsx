"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  ArrowDownLeft,
  ArrowUpRight,
  Database,
  Mail,
  MessageSquareText,
  Plus,
  RefreshCw,
  Search,
  Sparkles,
  TrendingUp,
  Upload,
  X,
} from "lucide-react";
import {
  Bucket,
  CategoryOption,
  CoachAnswer,
  InsightsResponse,
  TransactionRecord,
  formatINR,
  formatLakh,
  kharchaApi,
} from "@/lib/api";

const BUCKET_STYLES: Record<Bucket, string> = {
  needs: "bg-slate-100 text-slate-700 border-slate-200",
  wants: "bg-amber-50 text-amber-800 border-amber-200",
  avoidable: "bg-rose-50 text-rose-700 border-rose-200",
  income: "bg-emerald-50 text-emerald-700 border-emerald-200",
  transfer: "bg-indigo-50 text-indigo-700 border-indigo-200",
};

const SEVERITY_STYLES: Record<string, string> = {
  warning: "border-amber-300 bg-amber-50/70",
  opportunity: "border-emerald-300 bg-emerald-50/70",
  positive: "border-teal-200 bg-teal-50/60",
  info: "border-slate-200 bg-white",
};

const QUICK_PROMPTS = [
  "What if I SIP my food delivery spend?",
  "What spiked vs my 3-month average?",
  "Summarize my recurring subscriptions",
  "How is my savings rate looking?",
];

export default function Dashboard() {
  const [selectedMonth, setSelectedMonth] = useState<string>("");
  const [insightsData, setInsightsData] = useState<InsightsResponse | null>(null);
  const [transactions, setTransactions] = useState<TransactionRecord[]>([]);
  const [categories, setCategories] = useState<CategoryOption[]>([]);
  const [categoryFilter, setCategoryFilter] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  // Coach Q&A state
  const [question, setQuestion] = useState<string>("");
  const [coachReply, setCoachReply] = useState<CoachAnswer | null>(null);
  const [askingCoach, setAskingCoach] = useState<boolean>(false);

  // Ingest modal state
  const [ingestOpen, setIngestOpen] = useState<boolean>(false);
  const [pasteText, setPasteText] = useState<string>("");
  const [ingesting, setIngesting] = useState<boolean>(false);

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
        if (!selectedMonth && activeMonth) {
          setSelectedMonth(activeMonth);
        }
        const txns = await kharchaApi.getTransactions({
          month: activeMonth && activeMonth !== "all" ? activeMonth : undefined,
          category: categoryFilter || undefined,
          q: searchQuery || undefined,
        });
        setTransactions(txns);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Could not reach Kharcha backend API");
      } finally {
        setLoading(false);
      }
    },
    [categories, categoryFilter, searchQuery, selectedMonth]
  );

  useEffect(() => {
    loadData();
  }, [loadData]);

  const handleSeedDemo = async () => {
    try {
      const res = await kharchaApi.seedDemo(false);
      showToast(`Loaded demo data: ${res.created} created, ${res.deduped} deduped.`);
      setSelectedMonth("");
      await loadData("");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to load demo data");
    }
  };

  const handleSyncGmail = async () => {
    try {
      const res = await kharchaApi.syncGmail();
      showToast(res.message);
      if (res.created > 0) await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Gmail sync failed");
    }
  };

  const handleFixTag = async (txnId: number, newCategory: string) => {
    try {
      const updated = await kharchaApi.updateCategory(txnId, newCategory);
      showToast(`Tagged ${updated.merchant || "transaction"} -> ${newCategory} (rule remembered)`);
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Failed to update category");
    }
  };

  const handleAskCoach = async (promptText?: string) => {
    const q = (promptText ?? question).trim();
    if (!q) return;
    setAskingCoach(true);
    try {
      const ans = await kharchaApi.askCoach(q, selectedMonth || undefined);
      setCoachReply(ans);
      if (!promptText) setQuestion("");
    } catch (err) {
      showToast(err instanceof Error ? err.message : "Coach request failed");
    } finally {
      setAskingCoach(false);
    }
  };

  const handlePasteSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pasteText.trim()) return;
    setIngesting(true);
    try {
      const res = await kharchaApi.ingestPaste(pasteText);
      showToast(`Ingested ${res.total}: ${res.created} created, ${res.deduped} deduped, ${res.ignored} ignored.`);
      setPasteText("");
      setIngestOpen(false);
      await loadData();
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
      showToast(`CSV imported ${res.total} rows: ${res.created} created, ${res.deduped} deduped.`);
      setIngestOpen(false);
      await loadData();
    } catch (err) {
      showToast(err instanceof Error ? err.message : "CSV upload failed");
    } finally {
      setIngesting(false);
      e.target.value = "";
    }
  };

  const analytics = insightsData?.analytics;
  const maxCatAmt = analytics?.categories.reduce((m, c) => Math.max(m, c.amount), 0) || 1;

  return (
    <div className="min-h-screen bg-[#f6f8f7] text-slate-900">
      {/* Top Bar */}
      <header className="sticky top-0 z-20 border-b border-slate-200/80 bg-white/90 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-emerald-600 font-bold text-white shadow-sm">
              ₹
            </div>
            <div>
              <h1 className="text-lg font-semibold tracking-tight text-slate-900">Kharcha</h1>
              <p className="text-xs text-slate-500">AI Expense Agent · Code computes, LLM coaches</p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {analytics && analytics.available_months.length > 0 && (
              <select
                aria-label="Select month"
                value={selectedMonth}
                onChange={(e) => setSelectedMonth(e.target.value)}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 shadow-sm focus:border-emerald-500 focus:outline-none"
              >
                {analytics.available_months.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
                <option value="all">All months</option>
              </select>
            )}

            <button
              onClick={handleSyncGmail}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 shadow-sm hover:bg-slate-50"
            >
              <Mail className="h-4 w-4 text-slate-500" />
              Gmail Sync
            </button>

            <button
              onClick={() => setIngestOpen(true)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-1.5 text-sm font-medium text-white shadow-sm hover:bg-emerald-700"
            >
              <Plus className="h-4 w-4" />
              Ingest Alerts / CSV
            </button>
          </div>
        </div>
      </header>

      {/* Toast */}
      {toast && (
        <div className="fixed bottom-5 right-5 z-50 rounded-xl border border-slate-800 bg-slate-900 px-4 py-2.5 text-sm text-white shadow-lg">
          {toast}
        </div>
      )}

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-6">
        {error && (
          <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">
            <p className="font-medium">Backend connection error</p>
            <p className="mt-1 text-rose-700">
              {error}. Make sure the FastAPI server is running on{" "}
              <code className="rounded bg-rose-100 px-1 py-0.5 font-mono text-xs">http://localhost:8000</code>.
            </p>
          </div>
        )}

        {/* Empty State */}
        {!loading && analytics && analytics.txn_count === 0 && analytics.available_months.length === 0 && (
          <div className="rounded-2xl border border-dashed border-emerald-300 bg-white p-8 text-center shadow-sm">
            <div className="mx-auto flex h-12 w-12 items-center justify-center rounded-2xl bg-emerald-50 text-emerald-600">
              <Database className="h-6 w-6" />
            </div>
            <h2 className="mt-4 text-lg font-semibold text-slate-900">No transactions in Kharcha yet</h2>
            <p className="mx-auto mt-1 max-w-md text-sm text-slate-500">
              Load 3 months of synthetic Indian bank/UPI alerts (with a Food Delivery spike, recurring subscriptions,
              and cross-channel dedupe) or paste your own alerts.
            </p>
            <div className="mt-5 flex justify-center gap-3">
              <button
                onClick={handleSeedDemo}
                className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-emerald-700"
              >
                <Sparkles className="h-4 w-4" />
                Load Demo Data
              </button>
              <button
                onClick={() => setIngestOpen(true)}
                className="inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
              >
                <Upload className="h-4 w-4" />
                Paste SMS / Upload CSV
              </button>
            </div>
          </div>
        )}

        {/* KPI Cards */}
        {analytics && (analytics.txn_count > 0 || analytics.available_months.length > 0) && (
          <>
            <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <KpiCard
                label="Monthly Income"
                value={formatINR(analytics.income)}
                sub={`${analytics.txn_count} transactions in ${analytics.month}`}
                tone="emerald"
              />
              <KpiCard
                label="Total Spend"
                value={formatINR(analytics.total_spend)}
                sub={`Avoidable: ${formatINR(analytics.bucket_split.avoidable)} (${analytics.bucket_split.avoidable_pct}%)`}
                tone="slate"
              />
              <KpiCard
                label="Investments (SIP)"
                value={formatINR(analytics.investments)}
                sub="Excluded from spend"
                tone="indigo"
              />
              <KpiCard
                label="Net Savings"
                value={formatINR(analytics.net_savings)}
                sub={`${analytics.savings_rate_pct.toFixed(1)}% savings rate`}
                tone={analytics.savings_rate_pct >= 20 ? "emerald" : "amber"}
              />
            </section>

            {/* Needs / Wants / Avoidable Split Bar */}
            <section className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold text-slate-900">Needs / Wants / Avoidable Split</h2>
                <div className="flex flex-wrap gap-4 text-xs text-slate-600 tabular-nums">
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-slate-700" />
                    Needs: {formatINR(analytics.bucket_split.needs)} ({analytics.bucket_split.needs_pct}%)
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-amber-400" />
                    Wants: {formatINR(analytics.bucket_split.wants)} ({analytics.bucket_split.wants_pct}%)
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <span className="h-2.5 w-2.5 rounded-full bg-rose-500" />
                    Avoidable: {formatINR(analytics.bucket_split.avoidable)} ({analytics.bucket_split.avoidable_pct}%)
                  </span>
                </div>
              </div>
              <div className="mt-3 flex h-3 w-full overflow-hidden rounded-full bg-slate-100">
                <div
                  style={{ width: `${analytics.bucket_split.needs_pct}%` }}
                  className="bg-slate-700 transition-all"
                />
                <div
                  style={{ width: `${analytics.bucket_split.wants_pct}%` }}
                  className="bg-amber-400 transition-all"
                />
                <div
                  style={{ width: `${analytics.bucket_split.avoidable_pct}%` }}
                  className="bg-rose-500 transition-all"
                />
              </div>
            </section>

            {/* Coach Insights + Ask Coach */}
            <section className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              <div className="space-y-3 lg:col-span-7">
                <div className="flex items-center justify-between">
                  <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900">
                    <Sparkles className="h-4 w-4 text-emerald-600" />
                    Grounded Coach Insights
                  </h2>
                  <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-600">
                    {insightsData?.coach_mode === "llm_grounded" ? "Sonnet + Fact Guard" : "Fact-Engineered"}
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-3">
                  {insightsData?.insights.map((ins) => (
                    <div
                      key={ins.id}
                      className={`rounded-2xl border p-4 shadow-sm ${SEVERITY_STYLES[ins.severity] || SEVERITY_STYLES.info}`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <span className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                          {ins.title}
                        </span>
                        {ins.severity === "warning" && <AlertTriangle className="h-4 w-4 text-amber-600" />}
                        {ins.severity === "opportunity" && <TrendingUp className="h-4 w-4 text-emerald-600" />}
                      </div>
                      <p className="mt-1 text-sm font-semibold text-slate-900">{ins.headline}</p>
                      <p className="mt-1 text-sm text-slate-600">{ins.detail}</p>
                      {ins.assumption && (
                        <p className="mt-2 text-xs text-slate-500">Assumption: {ins.assumption}</p>
                      )}
                    </div>
                  ))}
                </div>
              </div>

              {/* Ask Coach Box */}
              <div className="flex flex-col justify-between rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm lg:col-span-5">
                <div>
                  <h2 className="flex items-center gap-2 text-base font-semibold text-slate-900">
                    <MessageSquareText className="h-4 w-4 text-emerald-600" />
                    Ask Kharcha Coach
                  </h2>
                  <p className="mt-1 text-xs text-slate-500">
                    Answers are strictly validated against computed analytics—never hallucinated math.
                  </p>

                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {QUICK_PROMPTS.map((qp) => (
                      <button
                        key={qp}
                        type="button"
                        onClick={() => handleAskCoach(qp)}
                        className="rounded-full border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs text-slate-700 hover:border-emerald-300 hover:bg-emerald-50"
                      >
                        {qp}
                      </button>
                    ))}
                  </div>

                  {coachReply && (
                    <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3.5 text-sm">
                      <p className="text-xs font-medium text-emerald-800">Q: {coachReply.question}</p>
                      <p className="mt-1.5 leading-relaxed text-slate-800">{coachReply.answer}</p>
                      <p className="mt-2 text-[11px] text-slate-500">
                        Mode: {coachReply.mode} · Grounded: {coachReply.grounded ? "Verified" : "No"}
                      </p>
                    </div>
                  )}
                </div>

                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    handleAskCoach();
                  }}
                  className="mt-4 flex gap-2"
                >
                  <input
                    type="text"
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    placeholder="Ask about delivery spend, SIPs, spikes..."
                    className="flex-1 rounded-xl border border-slate-200 px-3 py-2 text-sm focus:border-emerald-500 focus:outline-none"
                  />
                  <button
                    type="submit"
                    disabled={askingCoach}
                    className="rounded-xl bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    {askingCoach ? "..." : "Ask"}
                  </button>
                </form>
              </div>
            </section>

            {/* Category Breakdown + Recurring + SIP Table */}
            <section className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Category Chart */}
              <div className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm lg:col-span-7">
                <div className="flex items-center justify-between">
                  <h2 className="text-base font-semibold text-slate-900">Category Breakdown</h2>
                  {categoryFilter && (
                    <button
                      onClick={() => setCategoryFilter("")}
                      className="text-xs font-medium text-emerald-700 hover:underline"
                    >
                      Clear filter ({categoryFilter})
                    </button>
                  )}
                </div>
                <div className="mt-4 space-y-3">
                  {analytics.categories.map((cat) => {
                    const widthPct = Math.max(4, Math.round((cat.amount / maxCatAmt) * 100));
                    const isSpike = cat.delta_vs_avg_pct !== null && cat.delta_vs_avg_pct >= 25;
                    return (
                      <button
                        key={cat.category}
                        type="button"
                        onClick={() =>
                          setCategoryFilter((prev) => (prev === cat.category ? "" : cat.category))
                        }
                        className="block w-full text-left group"
                      >
                        <div className="flex items-center justify-between text-sm">
                          <div className="flex items-center gap-2">
                            <span className="font-medium text-slate-800 group-hover:text-emerald-700">
                              {cat.category}
                            </span>
                            <span
                              className={`rounded-md border px-1.5 py-0.5 text-[10px] font-medium uppercase ${BUCKET_STYLES[cat.bucket]}`}
                            >
                              {cat.bucket}
                            </span>
                            {isSpike && (
                              <span className="rounded-md bg-rose-100 px-1.5 py-0.5 text-[10px] font-semibold text-rose-700">
                                +{cat.delta_vs_avg_pct}% vs avg
                              </span>
                            )}
                          </div>
                          <span className="font-medium text-slate-900 tabular-nums">
                            {formatINR(cat.amount)}{" "}
                            <span className="text-xs text-slate-400">({cat.pct_of_spend}%)</span>
                          </span>
                        </div>
                        <div className="mt-1.5 h-2 w-full rounded-full bg-slate-100">
                          <div
                            style={{ width: `${widthPct}%` }}
                            className={`h-2 rounded-full transition-all ${
                              cat.bucket === "avoidable"
                                ? "bg-rose-500"
                                : cat.bucket === "wants"
                                ? "bg-amber-400"
                                : "bg-emerald-600"
                            }`}
                          />
                        </div>
                      </button>
                    );
                  })}
                </div>
              </div>

              {/* Recurring & SIP Compounding */}
              <div className="space-y-6 lg:col-span-5">
                <div className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
                  <h2 className="text-base font-semibold text-slate-900">Recurring & Subscriptions</h2>
                  <div className="mt-3 divide-y divide-slate-100">
                    {analytics.recurring.length === 0 ? (
                      <p className="text-sm text-slate-500">Need ≥2 months of data to detect recurring charges.</p>
                    ) : (
                      analytics.recurring.slice(0, 6).map((item) => (
                        <div key={`${item.merchant}-${item.category}`} className="flex items-center justify-between py-2.5 text-sm">
                          <div>
                            <p className="font-medium text-slate-800">{item.merchant}</p>
                            <p className="text-xs text-slate-500">
                              {item.category} · {item.months_seen} months
                            </p>
                          </div>
                          <div className="text-right tabular-nums">
                            <p className="font-medium text-slate-900">{formatINR(item.avg_amount)}/mo</p>
                            <p className="text-xs text-slate-400">{formatLakh(item.annual_run_rate)}/yr</p>
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>

                {analytics.sip_opportunities.length > 0 && (
                  <div className="rounded-2xl border border-emerald-200 bg-white p-5 shadow-sm">
                    <h2 className="text-base font-semibold text-slate-900">SIP Opportunity Cost (12% p.a.)</h2>
                    <div className="mt-3 space-y-2.5">
                      {analytics.sip_opportunities.map((opp) => (
                        <div key={opp.label} className="rounded-xl bg-emerald-50/60 p-3 text-sm">
                          <div className="flex items-center justify-between">
                            <span className="font-medium text-slate-800">{opp.label}</span>
                            <span className="font-semibold text-emerald-700 tabular-nums">
                              {formatINR(opp.monthly_amount)}/mo
                            </span>
                          </div>
                          <p className="mt-1 text-xs text-slate-600 tabular-nums">
                            5-yr SIP: <strong>{formatLakh(opp.fv_5yr)}</strong> · 10-yr SIP:{" "}
                            <strong>{formatLakh(opp.fv_10yr)}</strong>
                          </p>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </section>

            {/* Transactions Table + Fix-a-tag */}
            <section className="rounded-2xl border border-slate-200/80 bg-white shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 p-5">
                <div>
                  <h2 className="text-base font-semibold text-slate-900">Transactions (Click category to fix-a-tag)</h2>
                  <p className="text-xs text-slate-500">
                    Re-tagging a merchant saves a rule so future alerts auto-categorize automatically.
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <div className="relative">
                    <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-400" />
                    <input
                      type="text"
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="Search merchant or ref..."
                      className="rounded-xl border border-slate-200 py-1.5 pl-9 pr-3 text-sm focus:border-emerald-500 focus:outline-none"
                    />
                  </div>
                  <button
                    onClick={() => loadData()}
                    className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-3 py-1.5 text-sm text-slate-600 hover:bg-slate-50"
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    Refresh
                  </button>
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-xs uppercase text-slate-500">
                    <tr>
                      <th className="px-5 py-3">Date</th>
                      <th className="px-5 py-3">Merchant</th>
                      <th className="px-5 py-3">Channel / Sources</th>
                      <th className="px-5 py-3">Category (Fix-a-tag)</th>
                      <th className="px-5 py-3 text-right">Amount</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {transactions.map((txn) => (
                      <tr key={txn.id} className="hover:bg-slate-50/70">
                        <td className="whitespace-nowrap px-5 py-3 text-xs text-slate-500 tabular-nums">
                          {txn.occurred_at.slice(0, 10)}
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex items-center gap-2">
                            {txn.direction === "credit" ? (
                              <ArrowDownLeft className="h-4 w-4 text-emerald-600" />
                            ) : (
                              <ArrowUpRight className="h-4 w-4 text-slate-400" />
                            )}
                            <div>
                              <p className="font-medium text-slate-900">{txn.merchant || "Unknown"}</p>
                              {txn.ref && <p className="font-mono text-[11px] text-slate-400">Ref {txn.ref}</p>}
                            </div>
                          </div>
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex flex-wrap items-center gap-1">
                            <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[11px] font-medium uppercase text-slate-600">
                              {txn.channel}
                            </span>
                            {txn.sources.map((src) => (
                              <span
                                key={src}
                                className="rounded bg-emerald-50 px-1.5 py-0.5 text-[11px] font-medium text-emerald-700"
                              >
                                {src}
                              </span>
                            ))}
                          </div>
                        </td>
                        <td className="px-5 py-3">
                          <div className="flex items-center gap-1.5">
                            <select
                              aria-label={`Category for ${txn.merchant || txn.id}`}
                              value={txn.category}
                              onChange={(e) => handleFixTag(txn.id, e.target.value)}
                              className={`rounded-lg border px-2 py-1 text-xs font-medium focus:outline-none ${BUCKET_STYLES[txn.bucket]}`}
                            >
                              {categories.map((c) => (
                                <option key={c.name} value={c.name}>
                                  {c.name}
                                </option>
                              ))}
                            </select>
                            {txn.category_source === "user" && (
                              <span className="text-[10px] font-medium text-emerald-700">remembered</span>
                            )}
                          </div>
                        </td>
                        <td
                          className={`whitespace-nowrap px-5 py-3 text-right font-semibold tabular-nums ${
                            txn.direction === "credit" ? "text-emerald-700" : "text-slate-900"
                          }`}
                        >
                          {txn.direction === "credit" ? "+" : "-"}
                          {formatINR(txn.amount)}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </main>

      {/* Ingest Modal */}
      {ingestOpen && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4 backdrop-blur-sm">
          <div className="w-full max-w-xl rounded-2xl bg-white p-6 shadow-xl">
            <div className="flex items-center justify-between">
              <h3 className="text-base font-semibold text-slate-900">Ingest Bank / UPI Alerts or CSV</h3>
              <button
                onClick={() => setIngestOpen(false)}
                className="rounded-lg p-1 text-slate-400 hover:bg-slate-100 hover:text-slate-600"
              >
                <X className="h-5 w-5" />
              </button>
            </div>

            <form onSubmit={handlePasteSubmit} className="mt-4 space-y-3">
              <label className="block text-xs font-medium text-slate-600">
                Paste SMS / Email Alert(s) (one per line or blank-line separated)
              </label>
              <textarea
                rows={5}
                value={pasteText}
                onChange={(e) => setPasteText(e.target.value)}
                placeholder="Rs.450.00 spent on HDFC Bank Card x4821 at SWIGGY on 2026-12-16:20:15:32."
                className="w-full rounded-xl border border-slate-200 p-3 font-mono text-xs focus:border-emerald-500 focus:outline-none"
              />
              <div className="flex items-center justify-between gap-3">
                <label className="inline-flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50">
                  <Upload className="h-4 w-4 text-slate-500" />
                  Upload Bank Statement CSV
                  <input type="file" accept=".csv,text/csv" onChange={handleCsvUpload} className="hidden" />
                </label>

                <button
                  type="submit"
                  disabled={ingesting || !pasteText.trim()}
                  className="rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  {ingesting ? "Ingesting..." : "Extract & Tag"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}

function KpiCard({
  label,
  value,
  sub,
  tone,
}: {
  label: string;
  value: string;
  sub: string;
  tone: "emerald" | "slate" | "indigo" | "amber";
}) {
  const accent = {
    emerald: "text-emerald-700",
    slate: "text-slate-900",
    indigo: "text-indigo-700",
    amber: "text-amber-700",
  }[tone];

  return (
    <div className="rounded-2xl border border-slate-200/80 bg-white p-5 shadow-sm">
      <p className="text-xs font-medium uppercase tracking-wider text-slate-500">{label}</p>
      <p className={`mt-2 text-2xl font-bold tracking-tight tabular-nums ${accent}`}>{value}</p>
      <p className="mt-1 text-xs text-slate-500">{sub}</p>
    </div>
  );
}
