# Deploying Dellivery NDR Rescue on Render (₹0 Free Tier + Free Postgres)

The simplest ₹0-budget production-minded setup uses:
1. **Render Free Web Service** — serves both FastAPI and the built React/Vite frontend (`frontend/dist`) from one URL (`render.yaml`).
2. **Free Hosted Postgres (Neon or Supabase)** — persistent storage across Render restarts/redeploys via `DATABASE_URL` (falls back to SQLite locally when `DATABASE_URL` is unset).
3. **GitHub Actions Keep-Warm Cron** — pings `/health` every 10 minutes (`.github/workflows/keep-warm.yml`) so Render never sleeps and automated eval tests don't hit a slow cold start.

---

## 1. Create a Free Hosted Postgres Database (Neon or Supabase)

### Option A — Neon (recommended, fastest setup)
1. Sign up free at [neon.tech](https://neon.tech) and create a project (region closest to Render, e.g. Singapore or US East).
2. Click **Connect** → copy the **Connection string** (starts with `postgresql://...` and ends with `?sslmode=require`).
3. Use the **pooled** or direct URL — our backend sets `prepare_threshold=None` in `psycopg`, so both work cleanly with PgBouncer pooling.

### Option B — Supabase
1. Sign up free at [supabase.com](https://supabase.com) and create a project.
2. Go to **Project Settings → Database → Connection string → URI** (Transaction or Session pooler).
3. Ensure `?sslmode=require` is appended (add it if missing).

*(Tables are created automatically on app startup by `Database.init_schema()` — no manual migration step needed.)*

---

## 2. Deploy via Render Blueprint (`render.yaml`)
1. Push this repository to **GitHub** (`.env` and `*.db` are gitignored).
2. In [dashboard.render.com](https://dashboard.render.com), click **New +** → **Blueprint** → select your repository.
3. Fill in the three `sync: false` secrets:
   - `TMS_API_KEY` → your Dellivery TMS sandbox Bearer key.
   - `GEMINI_API_KEY` → your Gemini free-tier API key from Google AI Studio.
   - `DATABASE_URL` → your Neon or Supabase `postgresql://...?sslmode=require` URL.
4. Click **Apply**. Render installs `backend/requirements.txt` (including `psycopg[binary]`), builds `frontend/dist`, starts `uvicorn`, and checks `/health`.

---

## 3. Enable the 10-Minute Keep-Warm Ping (GitHub Actions)
The workflow [`.github/workflows/keep-warm.yml`](../.github/workflows/keep-warm.yml) is already added to the repo.

1. Go to your GitHub repo → **Settings → Secrets and variables → Actions → Variables**.
2. Click **New repository variable**:
   - **Name:** `HEALTH_URL`
   - **Value:** `https://<YOUR-APP>.onrender.com/health` (replace with your actual Render URL).
3. Go to the **Actions** tab → **Keep API Warm** → **Run workflow** once to confirm it returns HTTP `200`.
4. Remember to disable the workflow once results are out so you don't waste Actions minutes.

*(Note: GitHub Actions scheduled crons run roughly every 10 minutes with occasional 1–5 min jitter, which comfortably prevents Render's 15-minute idle sleep on Free Web Services. Note that Neon free compute may still auto-suspend after 5 min, waking in ~1–2s when a real query arrives.)*

---

## 4. Post-Deploy Verification
1. Open `https://<YOUR-APP>.onrender.com/health` and confirm:
   ```json
   {"status":"ok","eval_mode":true,"llm_provider":"gemini","database":"postgres"}
   ```
   (`"database": "postgres"` confirms Neon/Supabase is wired properly.)
2. Open `https://<YOUR-APP>.onrender.com` → **Operations Dashboard** → click **Sync Open NDRs (TMS)**.
3. Test **Customer Chat** and the red **STOP Messages** button.
4. Confirm evaluation hooks are reachable:
   - `POST https://<YOUR-APP>.onrender.com/api/eval/conversations`
   - `POST https://<YOUR-APP>.onrender.com/api/eval/conversations/{id}/messages`

---

## 5. Notes & Caveats
- **Legacy `postgres://` URLs:** Normalized automatically to `postgresql://` in `backend/app/db.py`.
- **Rate limit:** Keep `TMS_RATE_LIMIT_RPM=28` (default) to stay under the TMS sandbox's 30 req/min/key cap.
- **Security:** Never commit `.env` or paste real keys into GitHub Actions variables (use `HEALTH_URL` only — the public health endpoint exposes no secrets).
