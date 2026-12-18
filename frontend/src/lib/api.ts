export type Bucket = "needs" | "wants" | "avoidable" | "income" | "transfer";

export interface CategoryOption {
  name: string;
  bucket: Bucket;
}

export interface CategoryBreakdown {
  category: string;
  bucket: Bucket;
  amount: number;
  count: number;
  pct_of_spend: number;
  prev_month_amount: number;
  trailing_avg: number;
  delta_vs_avg_pct: number | null;
}

export interface RecurringItem {
  merchant: string;
  category: string;
  avg_amount: number;
  months_seen: number;
  annual_run_rate: number;
}

export interface SpikeAlert {
  category: string;
  current_amount: number;
  baseline_avg: number;
  increase_pct: number;
  extra_amount: number;
}

export interface SipOpportunity {
  label: string;
  monthly_amount: number;
  fv_5yr: number;
  fv_10yr: number;
  assumption: string;
}

export interface AnalyticsSummary {
  month: string;
  available_months: string[];
  txn_count: number;
  income: number;
  total_spend: number;
  investments: number;
  transfers: number;
  net_savings: number;
  savings_rate_pct: number;
  bucket_split: {
    needs: number;
    wants: number;
    avoidable: number;
    needs_pct: number;
    wants_pct: number;
    avoidable_pct: number;
  };
  categories: CategoryBreakdown[];
  recurring: RecurringItem[];
  spikes: SpikeAlert[];
  sip_opportunities: SipOpportunity[];
}

export interface CoachInsight {
  id: string;
  title: string;
  severity: "warning" | "opportunity" | "positive" | "info";
  headline: string;
  detail: string;
  numbers: Record<string, unknown>;
  assumption: string | null;
}

export interface InsightsResponse {
  month: string;
  analytics: AnalyticsSummary;
  insights: CoachInsight[];
  coach_mode: string;
}

export interface TransactionRecord {
  id: number;
  amount: string;
  direction: "debit" | "credit";
  channel: string;
  merchant: string | null;
  merchant_norm: string;
  account_last4: string | null;
  ref: string | null;
  occurred_at: string;
  received_at: string;
  sources: string[];
  parser: string;
  confidence: number;
  category: string;
  bucket: Bucket;
  category_source: string;
}

export interface AgentStep {
  tool: string;
  input: Record<string, unknown>;
  ok: boolean;
}

export interface CoachAnswer {
  month: string;
  question: string;
  answer: string;
  numbers_used: Record<string, unknown>;
  grounded: boolean;
  mode: "agent" | "llm_grounded" | "deterministic" | string;
  steps: AgentStep[];
}

export interface Me {
  id: string;
  email: string | null;
  name: string | null;
  is_guest: boolean;
  gmail_connected: boolean;
  gmail_email: string | null;
  gmail_last_sync_at: string | null;
  sms_forward_url: string;
  unread_notifications: number;
}

export interface AppNotification {
  id: number;
  title: string;
  body: string;
  severity: "info" | "warning" | "opportunity" | "positive" | string;
  source: string;
  created_at: string;
  read: boolean;
}

export interface AuthConfig {
  google_enabled: boolean;
  guest_enabled: boolean;
  llm_provider: string;
}

export interface SyncResponse {
  gmail: GmailSyncResult | null;
  watcher: { mode: string; signals: number; notifications: AppNotification[] } | null;
  skipped_reason: string | null;
}

export interface BatchIngestResponse {
  total: number;
  created: number;
  deduped: number;
  ignored: number;
}

export interface GmailSyncResult {
  configured: boolean;
  fetched: number;
  created: number;
  deduped: number;
  ignored: number;
  message: string;
}

export const API_BASE = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");

const TOKEN_KEY = "kharcha.session";
export const SIGNED_OUT_EVENT = "kharcha:signed-out";

export const session = {
  get: (): string | null => (typeof window === "undefined" ? null : window.localStorage.getItem(TOKEN_KEY)),
  set: (token: string) => window.localStorage.setItem(TOKEN_KEY, token),
  clear: () => window.localStorage.removeItem(TOKEN_KEY),
};

export class ApiError extends Error {
  constructor(message: string, public status: number) {
    super(message);
  }
}

async function apiFetch<T>(path: string, init?: RequestInit): Promise<T> {
  const token = session.get();
  const headers = new Headers(init?.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const res = await fetch(`${API_BASE}${path}`, { ...init, headers, cache: "no-store" });
  if (!res.ok) {
    if (res.status === 401 && token) {
      session.clear();
      window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    }
    let message = `Request failed (${res.status})`;
    try {
      const body = await res.json();
      if (typeof body?.detail === "string") message = body.detail;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(message, res.status);
  }
  return res.json() as Promise<T>;
}

export function formatINR(value: number | string): string {
  const num = typeof value === "string" ? Number(value) : value;
  if (!Number.isFinite(num)) return "₹0";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(num);
}

export function formatLakh(value: number): string {
  if (value >= 100_000) {
    return `₹${(value / 100_000).toFixed(1)}L`;
  }
  return formatINR(value);
}

export const kharchaApi = {
  getCategories: () => apiFetch<CategoryOption[]>("/categories"),
  getInsights: (month?: string) =>
    apiFetch<InsightsResponse>(`/insights${month ? `?month=${encodeURIComponent(month)}` : ""}`),
  getAnalytics: (month?: string) =>
    apiFetch<AnalyticsSummary>(`/analytics${month ? `?month=${encodeURIComponent(month)}` : ""}`),
  getTransactions: (params: { month?: string; category?: string; q?: string }) => {
    const sp = new URLSearchParams();
    if (params.month) sp.set("month", params.month);
    if (params.category) sp.set("category", params.category);
    if (params.q) sp.set("q", params.q);
    const qs = sp.toString();
    return apiFetch<TransactionRecord[]>(`/transactions${qs ? `?${qs}` : ""}`);
  },
  updateCategory: (txnId: number, category: string) =>
    apiFetch<TransactionRecord>(`/transactions/${txnId}/category`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ category, remember_merchant: true }),
    }),
  seedDemo: (force = false) =>
    apiFetch<{ created: number; deduped: number; existing: number }>(`/seed?force=${force}`, {
      method: "POST",
    }),
  ingestPaste: (raw_text: string) =>
    apiFetch<BatchIngestResponse>("/ingest/paste", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ raw_text }),
    }),
  ingestCsv: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return apiFetch<BatchIngestResponse>("/ingest/csv", {
      method: "POST",
      body: form,
    });
  },
  authConfig: () => apiFetch<AuthConfig>("/auth/config"),
  guestLogin: () => apiFetch<{ token: string; user: Me }>("/auth/guest", { method: "POST" }),
  googleLoginUrl: () => `${API_BASE}/auth/google/login`,
  gmailConnectUrl: () => apiFetch<{ url: string }>("/auth/google/gmail", { method: "POST" }),
  me: () => apiFetch<Me>("/me"),
  deleteAccount: () => apiFetch<{ status: string }>("/me", { method: "DELETE" }),
  clearData: () => apiFetch<{ status: string }>("/me/data/clear", { method: "POST" }),
  disconnectGmail: () => apiFetch<Me>("/me/gmail/disconnect", { method: "POST" }),
  rotateSmsToken: () => apiFetch<Me>("/me/sms-token/rotate", { method: "POST" }),
  sync: (force = false) => apiFetch<SyncResponse>(`/sync?force=${force}`, { method: "POST" }),
  notifications: () => apiFetch<AppNotification[]>("/notifications"),
  markNotificationsRead: () => apiFetch<{ status: string }>("/notifications/read", { method: "POST" }),
  askCoach: (question: string, month?: string) =>
    apiFetch<CoachAnswer>("/coach/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, month }),
    }),
};
