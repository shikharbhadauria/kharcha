# Kharcha — AI Expense Agent

Kharcha turns raw Indian bank, UPI, and card alerts into structured transactions, remembers your category fixes, detects recurring charges and 3-month spending spikes, and coaches you with grounded math (e.g., translating avoidable food delivery spend into a 10-year SIP at 12% p.a.).

**Core design rule:** *Regex first, LLM fallback; code computes, LLM explains.*

It is multi-user: sign in with Google (or try it as a guest), connect Gmail read-only, forward bank SMS to a private link, and a **watcher agent** flags what matters after every sync. The **coach agent** answers questions by calling tools over your own data, and every rupee amount it writes must match a tool result. Deploy guide: [DEPLOY.md](DEPLOY.md).

## Architecture

```mermaid
flowchart LR
    A["SMS forwarder<br/>(private per-user link)"] --> E["Ingest (per user)"]
    B["Gmail (per-user OAuth,<br/>sync on open + every 3h)"] --> E
    C["Paste / Bank CSV"] --> E
    E --> F["Extract<br/>Regex -> Haiku JSON fallback"]
    F --> G["Dedupe + SQLite<br/>(Ref/UTR or +-10 min)"]
    G --> H["Categorize<br/>User Rules -> Rules -> Haiku"]
    H --> I["Analyze (Pure Python)<br/>Totals, Recurring, Spikes, SIP FV"]
    I --> J["Coach (Sonnet + Fact Guard)<br/>Validates cited amounts"]
    I --> K["Next.js Dashboard"]
    J --> K
    I --> W["Watcher agent<br/>notify_user"]
    W --> K
    I --> L["MCP Server<br/>list_transactions / spend_summary / ask_coach"]
    J --> L
```

## Eval Results (`data/eval/alerts.jsonl`, 52 synthetic alerts)

Evaluated across HDFC, ICICI, SBI, Axis, Kotak, Yes Bank, IDFC First, PNB, Paytm, PhonePe, Google Pay, refunds, EMIs, duplicate pairs, and 10 realistic non-transactions (OTPs, upcoming e-mandates, bill-due notices, collect requests, declined txns, promos):

| Metric | Regex-only baseline (`use_llm=False`) | With LLM fallback (`FakeLLM` in CI) |
|---|---|---|
| Transaction detection | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Non-transaction rejection | 10 / 10 (100.0%) | 10 / 10 (100.0%) |
| Amount accuracy | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Direction accuracy | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Merchant accuracy | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Date/time accuracy | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Channel accuracy | 39 / 42 (92.9%) | 41 / 42 (97.6%) |
| Category accuracy | 40 / 42 (95.2%) | 42 / 42 (100.0%) |
| Cross-channel dedupe | 37 / 37 unique (100.0%) | 39 / 39 unique (100.0%) |

Run evals locally:

```bash
cd backend
uv run --no-sync python -m kharcha.eval
```

## Running Locally

### 1. Backend (FastAPI + SQLite)

```bash
cd backend
# If online, refresh lock & sync: uv lock && uv sync --group dev
uv run --no-sync uvicorn kharcha.api:app --reload --port 8000
```

All configuration is optional locally. Without it you get SQLite, guest sign-in and the rule-based coach. See `backend/.env.example` for every variable (Postgres `DATABASE_URL`, Google OAuth, `CRON_SECRET`, and Claude, Gemini or Ollama keys), and pass it with `--env-file .env`.

### 2. Frontend (Next.js Dashboard)

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000`, choose **Try it without an account**, then **Explore with demo data** to load 3 months of synthetic alerts. Or use **Add alerts** (paste or CSV) to test live extraction and inline **Fix-a-Tag** category overrides.

### 3. Tests

```bash
cd backend
uv run --no-sync pytest -v
```

### 4. MCP Server

Expose `list_transactions`, `spend_summary`, and `ask_coach` over stdio for Claude Desktop / Cursor:

```bash
cd backend
uv run --no-sync python -m kharcha.mcp_server
```

## Deployment

- **Backend**: [render.yaml](render.yaml) configures the FastAPI service on Render.
- **Frontend**: Deploy `frontend/` on Vercel with `NEXT_PUBLIC_API_URL` pointing to the Render backend URL.
