# Kharcha: AI expense agent (Razorpay AI Builders, due 12 Dec 2026)

Reads bank / UPI / card alerts, turns them into transactions, tags them, finds patterns,
and coaches you with numbers ("₹4,200 on delivery = ₹9.7L in a 10-yr SIP").

## Decisions (2 Dec 2026)

| Question | Call | Why |
|---|---|---|
| Stack | **Next.js (TypeScript) frontend + FastAPI (Python) agent backend** | AI-engineer roles (Razorpay included) expect Python for agents/evals; Next.js shows full-stack. Same shape as Company Radar, so it's fast to build. |
| Agent framework | LangGraph | Already on resume; graph = extract → categorize → analyze → coach |
| LLM | Claude Haiku for extract/tag fallback, Sonnet for coaching. Provider behind one interface | Cheap for high-volume parsing, better writing where it matters |
| DB | SQLite locally, Postgres (Neon/Supabase) for the demo | Zero setup now, real DB in prod |
| Deploy | Vercel (frontend) + Render (backend) | Same as Company Radar |

## Platform-independent ingestion

All channels feed one endpoint, `POST /ingest` with `{source, raw_text, received_at}`:

1. **Gmail** (OAuth, read-only, `gmail.readonly`): pulls bank/UPI/card alert emails by sender + query. Works on any phone.
2. **SMS webhook**: Android: an SMS-forwarder app (or Tasker) POSTs each bank SMS to `/ingest` with a per-user token. iPhone: Shortcuts "Message received" automation does the same. No native app needed.
3. **Paste / CSV upload** in the web app (bank statement CSV, or paste a few SMSs).
4. **MCP server**: exposes `list_transactions`, `spend_summary`, `ask_coach` so Claude (or any MCP client) can query your spending. (Mirrors the Focusly MCP work.)
5. v2 (write-up only): RBI Account Aggregator (Setu/Finvu sandbox) for consented bank data.

## Pipeline

1. **Extract**: deterministic regex parsers for common Indian alert formats first (HDFC, ICICI, SBI, Axis, Kotak, UPI apps); LLM fallback with a strict JSON schema for anything unparsed. Dedupe (same amount + ref/UTR within a time window, since email and SMS both arrive).
2. **Categorize**: merchant rules (Swiggy → Food delivery) → user corrections (remembered per merchant) → LLM fallback.
3. **Analyze** (pure code, no LLM): monthly totals, category trends, recurring/subscriptions, spikes vs 3-month average, needs/wants/avoidable split, savings rate.
4. **Coach** (LLM writes, code computes): each insight carries numbers from step 3; opportunity cost uses a fixed SIP formula (12% p.a. assumption, stated). The LLM never invents figures; insights are validated against the computed facts.

## Evals (the differentiator)

`data/eval/` ~50 labelled alerts (synthetic, realistic formats). Report extraction accuracy (amount/merchant/date/direction), categorization accuracy, and dedupe correctness in the README. CI runs them.

## Privacy

Public demo runs on synthetic seed data. Real data stays local / per-user. Store only parsed fields, not full email bodies. Read-only Gmail scope.

## 10-day plan

| Day | Work |
|---|---|
| 1–2 (2–3 Dec) | Backend skeleton, regex parsers + tests, synthetic data generator, eval set |
| 3 (4 Dec) | Gmail ingestion + SMS webhook + dedupe |
| 4 (5 Dec) | Categorization (rules + corrections + LLM) |
| 5–6 (6–7 Dec) | Analytics + coach (LangGraph) |
| 7–8 (8–9 Dec) | Next.js dashboard: month view, category chart, insights, correct-a-tag |
| 9 (10 Dec) | MCP server, deploy, README with eval numbers + architecture diagram |
| 10 (11 Dec) | Buffer, demo video, Razorpay form (submit by 12 Dec) |

## Status (multi-user SaaS, 18 Dec 2026)

Built, tested and pushed:
- **Accounts:** Google sign-in or guest accounts. Sessions are HMAC-signed bearer tokens (`kharcha/auth.py`). Every table carries `user_id`, and `KharchaStore` instances are bound to one user.
- **Database:** SQLite locally, Postgres via `DATABASE_URL` (`kharcha/db.py`, psycopg pool). Old SQLite files are migrated in place to user `local`.
- **Gmail per user:** OAuth with `gmail.readonly`. Refresh tokens are stored Fernet-encrypted, and processed message ids are remembered (`gmail_seen`). Sync runs on app open (2-minute cooldown) and on `/cron/sync-all`, which the GitHub Actions schedule calls every 3 hours.
- **SMS:** private per-user link `/ingest/sms/{token}` that can be rotated.
- **Coach agent:** a provider-agnostic tool loop (`llm.run_agent`, Claude or OpenAI-compatible) over read-only tools (`agent/tools.py`). Every ₹ amount must match a tool result or `calculate`, with one self-correction retry, then a deterministic fallback.
- **Watcher agent** (`agent/watcher.py`): code finds signals (spikes, subscriptions, large payments), and an agent decides what to send via `notify_user`, which rejects ungrounded amounts. Without an LLM, the top signals are sent as-is. Deduped by key.
- **Frontend:** sign-in screen, Connect Gmail, alerts bell, account menu (SMS link, disconnect, clear data, delete account), and the coach shows which lookups it made.
- **Deploy:** `render.yaml`, Vercel (root `frontend`), Neon, GitHub Actions cron. Steps are in DEPLOY.md.

Not done / next:
- Deployed 18 Dec 2026: frontend https://kharcha-shikhar.vercel.app (Vercel project `kharcha`, deployed with the CLI from `frontend/`; Vercel's GitHub link had expired, so pushes don't auto-deploy the frontend yet), API https://kharcha-api-23wh.onrender.com (Render blueprint, Singapore, auto-deploys from `main`), Neon project `kharcha` (Singapore), Google Cloud project `kharcha-518110` (OAuth app in Testing mode). Cron secrets are set in GitHub.
- Isolation is enforced in app code. Postgres row-level security is not enabled yet.
- No LLM key configured, so the agent paths are tested with scripted providers and mocked APIs, not live models.
- Google Testing mode limits Gmail access to 7 days per grant and 100 test users. Going public needs restricted-scope verification.
- Notifications are in-app only (no email or WhatsApp push yet). Billing (Razorpay) is not started.

## Status (health check, 16 Dec 2026)

Built and working end to end (verified locally): `/ingest` (SMS/Gmail/paste/CSV), regex parser + LLM fallback,
cross-source dedupe, categorizer with remembered fix-a-tag rules, analytics, grounded coach, Next.js dashboard,
MCP server (stdio). 26 tests pass; regex-only eval 40/42 txns (the 2 misses are free-form alerts meant for the LLM fallback).

Fixed in this check:
- MCP server crashed on import: `mcp` resolves to 2.x, where `FastMCP` became `MCPServer`. Now imports either.
- `uv.lock` was stale (missing `anthropic`, `mcp`, …); regenerated.
- Card alerts with the date before the merchant ("on 10-Dec-26 at AMAZON PAY. Avl Lmt…") saved with no merchant.
- CSV UPI narrations ("UPI-ZOMATO-zomato@hdfcbank-…") used the whole narration as merchant, so fix-a-tag rules
  didn't carry across CSV and SMS. Now uses the VPA.

Not done vs plan:
- `agent/graph.py` is a hand-rolled LangGraph-style graph; `langgraph` is not a dependency.
- Not deployed (no live Vercel/Render URL); Render uses SQLite in `/tmp` (resets on restart), not Postgres.
- Demo video and Razorpay submission: deadline (12 Dec) has passed; check whether it was submitted.

## Status (handoff, 2 Dec 2026)

**Done**
- `backend/` uv project (Python ≥3.12): FastAPI, pydantic, python-dateutil; pytest in the dev group.
- `backend/kharcha/models.py`: `ParsedTxn`, `RawAlert`, enums `Direction`, `Channel`, `Source`.
- `backend/kharcha/ingest/parser.py`: `parse_alert(text, now)`, a regex parser for Indian alerts. It returns `None` for non-transactions (OTP, upcoming autopay debits, bill due, UPI collect requests, declined/failed, promos) and skips balance amounts. Merchant priority: VPA → `UPI/P2M/<ref>/<name>` → ICICI "; X credited" → SBI "trf to" → card "at X on" → "to X on" → "from X on" → NEFT/IMPS "by …". Confidence = 0.5 + 0.2·merchant + 0.15·date + 0.15·ref. Below 0.6 returns None (meant for the LLM fallback).
- `backend/tests/test_parser.py`: 15 tests (8 formats, 6 non-transactions, 1 balance check). All pass.
- Run: `cd backend && uv sync --group dev && uv run pytest -q`
- `.gitignore`. Git repo initialised, nothing committed yet, no GitHub remote yet.

**Next (in order)**
1. `data/eval/alerts.jsonl`: about 50 synthetic labelled alerts (more banks: Kotak, Yes, IDFC, PNB, Paytm/PhonePe/GPay receipts, credit card statements, refunds, EMI). Add an `eval.py` that prints accuracy per field.
2. `kharcha/ingest/llm_parser.py`: LLM fallback with a strict JSON schema, used when `parse_alert` returns None but the text has an amount.
3. Storage (SQLModel + SQLite), dedupe (same amount + ref, or same amount within ±10 min across sources).
4. `POST /ingest` (per-user token for the SMS forwarder), Gmail sync (`gmail.readonly`, query by bank alert senders), CSV/paste upload.
5. Categorizer: merchant rules → remembered user corrections → LLM.
6. Analytics (pure code) + LangGraph coach (numbers from analytics only; SIP opportunity cost at 12% p.a., assumption stated).
7. Next.js dashboard (month view, category chart, insights, fix-a-tag), MCP server, deploy (Vercel + Render), README with eval numbers and an architecture diagram, a 2-minute demo video.

**Razorpay submission**
- Form: Razorpay AI Builders Typeform, https://razorpay.typeform.com/to/Aj64eENJ. **Deadline 12 Dec 2026.**
- It needs a live demo URL, a public repo, and a ≤300-char write-up (what you built, what you cut, what you'd do with 10 more hours).
- Contact answers: `~/Files/portforlio/job-hunt/application-answers.md`. An older Company Radar draft of the write-up is there too; replace it with Kharcha.
- Tracker: the Razorpay row in the Job Hunt Tracker sheet is "Draft". Set it to Applied after submitting.

**Draft write-up (≤300 chars, update with real numbers):**
Kharcha: an agent that reads bank/UPI alerts (Gmail, SMS webhook, CSV), tags spends and coaches with real numbers. Regex first, LLM fallback; code computes, LLM explains. Cut: Account Aggregator. Next 10h: AA sandbox + budget alerts.
