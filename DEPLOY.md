# Deploying Kharcha

The setup below costs nothing for a handful of users:

| Piece | Service | Free tier notes |
|---|---|---|
| Frontend (Next.js) | Vercel | Free Hobby plan |
| API (FastAPI) | Render web service | Sleeps after ~15 min idle; first request wakes it in ~1 min |
| Database | Neon Postgres | 0.5 GB is plenty for parsed transactions |
| Sign-in + Gmail | Google Cloud OAuth client | "Testing" mode: up to 100 test users |
| Scheduled sync | GitHub Actions (`.github/workflows/sync.yml`) | Runs every 3 hours |
| Models (optional) | Gemini free tier, Claude, or none | Without one, Kharcha is rule-based |

Do the steps in order: each one needs a URL from the one before.

## 1. Database: Neon

1. Create a project at neon.tech (region: Singapore or Mumbai if offered).
2. Copy the connection string, e.g. `postgresql://user:pass@ep-xxx.ap-southeast-1.aws.neon.tech/neondb?sslmode=require`.

Tables are created automatically on first start.

## 2. API: Render

1. On render.com: **New → Blueprint**, then pick this GitHub repo. Render reads `render.yaml`.
2. Fill in the variables it asks for:
   - `DATABASE_URL`: the Neon string.
   - `PUBLIC_API_URL`: `https://kharcha-api.onrender.com` (the service URL Render shows; fill it in after the first deploy if needed).
   - `FRONTEND_URL` and `KHARCHA_CORS_ORIGINS`: your Vercel URL from step 3, e.g. `https://kharcha.vercel.app`.
   - `CRON_SECRET`: any long random string. Generate one with
     `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
   - `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`: from step 4.
   - Model keys (optional, see step 6).
3. `KHARCHA_SECRET_KEY` is generated for you. It signs sessions and encrypts stored Gmail tokens, so **never change it after users connect Gmail.**
4. Check `https://<api>/health`. It should say `"database": "postgres"`.

## 3. Frontend: Vercel

1. On vercel.com: **Add New → Project**, import the repo, and set **Root Directory = `frontend`**.
2. Set the environment variable `NEXT_PUBLIC_API_URL=https://kharcha-api.onrender.com`.
3. Deploy, then put the Vercel URL into Render's `FRONTEND_URL` and `KHARCHA_CORS_ORIGINS`.

At this point the app works with "Try it without an account" (guest mode).

## 4. Google sign-in and Gmail

In console.cloud.google.com:

1. Create a project, then **APIs & Services → Library → enable "Gmail API"**.
2. **Google Auth Platform → Branding / Audience** (the OAuth consent screen):
   - User type **External**, publishing status **Testing**.
   - App name, support email, and the authorised domains `vercel.app` and `onrender.com` (or your own domain).
   - **Test users:** add your Gmail and each friend's Gmail. Only these accounts can sign in while you're in Testing.
3. **Data Access (Scopes):** add `openid`, `.../auth/userinfo.email`, `.../auth/userinfo.profile`, and `https://www.googleapis.com/auth/gmail.readonly`.
4. **Clients → Create client → Web application:**
   - Authorised redirect URI: `https://kharcha-api.onrender.com/auth/google/callback`
   - For local dev, also add `http://localhost:8000/auth/google/callback`.
5. Copy the client ID and secret into Render (step 2).

Limits while in Testing mode:
- Only the test users you add can sign in (max 100).
- Google expires Gmail access after **7 days** for apps in Testing, so users need to click **Connect Gmail** again weekly. Publishing the app removes this, but because `gmail.readonly` is a restricted scope, publishing requires Google's verification plus a yearly third-party security assessment.

## 5. Scheduled sync: GitHub Actions

In the repo on GitHub: **Settings → Secrets and variables → Actions → New repository secret**:

- `KHARCHA_API_URL` = `https://kharcha-api.onrender.com`
- `KHARCHA_CRON_SECRET` = the same value as Render's `CRON_SECRET`

`.github/workflows/sync.yml` then calls `/cron/sync-all` every 3 hours. You can run it by hand from the **Actions** tab. The app also syncs whenever someone opens it.

## 6. Models (optional)

Set one of these on Render:

| Option | Variables |
|---|---|
| Claude | `ANTHROPIC_API_KEY` (defaults: coach `claude-opus-5-5`, parsing `claude-haiku-5-5`; override with `KHARCHA_COACH_MODEL` / `KHARCHA_FAST_MODEL`) |
| Gemini free tier | `OPENAI_API_KEY=<AI Studio key>`, `OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/`, `KHARCHA_FAST_MODEL` and `KHARCHA_COACH_MODEL` set to a current Gemini model (e.g. `gemini-2.5-flash`) |
| None | Leave all unset. Parsing is regex-only and the coach and watcher use fixed rules |

`KHARCHA_COACH_DAILY_LIMIT` (default 40) caps coach questions per user per day.

## 7. Phone SMS (optional, per user)

Each user finds their private link under **account menu → SMS forwarding link**.

- **Android:** install an SMS-forwarding app (e.g. "SMS Forwarder"). Add a webhook rule with method POST, the user's link as the URL, and body `{"text": "%body%"}` or the raw message. Filter by bank sender IDs.
- **iPhone:** in Shortcuts, create a **Personal Automation → Message** whose text contains "debited" / "spent" / "credited". Have it run **Get Contents of URL** (POST, JSON body `text` = the message).

If a link leaks, the refresh button next to it makes a new one and disables the old one.

## Local development

```bash
cd backend && cp .env.example .env   # optional
uv run uvicorn kharcha.api:app --reload --port 8000 --env-file .env
cd frontend && npm install && npm run dev
```

To try Google sign-in locally, set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` in `backend/.env` and add the localhost redirect URI from step 4.

Run the multi-user tests against Postgres:
`KHARCHA_TEST_DATABASE_URL=postgresql://... uv run pytest -q`
