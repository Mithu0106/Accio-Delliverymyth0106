# Deploying Dellivery NDR Rescue on Render (₹0 Free Tier)

The simplest ₹0-budget setup deploys **both** the FastAPI backend and the built React/Vite frontend as a **single free Render Web Service** (`render.yaml` is already configured in the repo root). FastAPI automatically serves `frontend/dist` when present, so there are no CORS issues and only one URL to share.

---

## 1. Prerequisites
1. Push this repository to **GitHub** (make sure `.env` and `*.db` are **not** committed — `.gitignore` already excludes them).
2. Obtain a **TMS Sandbox API key** (free):
   ```powershell
   Invoke-RestMethod -Method Post -Uri "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants" `
     -ContentType "application/json" -Body '{"name":"dellivery-render"}'
   ```
   Save the returned `api_key`.
3. Obtain a **Gemini Free-Tier API key** from Google AI Studio (`aistudio.google.com`).

---

## 2. Deploy via Render Blueprint (`render.yaml`)
1. Sign in to [dashboard.render.com](https://dashboard.render.com) with GitHub.
2. Click **New +** → **Blueprint** → select your GitHub repository.
3. Render reads `render.yaml` and prompts for the two `sync: false` secrets:
   - `TMS_API_KEY` → paste your TMS sandbox Bearer key.
   - `GEMINI_API_KEY` → paste your Gemini free-tier key.
4. Click **Apply**. Render will:
   - Install Python dependencies from `backend/requirements.txt`.
   - Build the React UI (`cd frontend && npm ci && npm run build`).
   - Start Uvicorn: `PYTHONPATH=backend uvicorn app.main:app --host 0.0.0.0 --port $PORT`.
   - Verify `/health`.

*(If you prefer manual setup instead of Blueprint: **New + → Web Service**, Runtime **Python 3**, Plan **Free**, and copy the `buildCommand`, `startCommand`, and `envVars` from `render.yaml`.)*

---

## 3. Post-Deploy Verification
Once your service URL (e.g. `https://dellivery-ndr-rescue.onrender.com`) is live:
1. Check health: `GET https://<your-app>.onrender.com/health` → `{"status":"ok","eval_mode":true,"llm_provider":"gemini"}`.
2. Open `https://<your-app>.onrender.com` → **Operations Dashboard** → click **Sync Open NDRs (TMS)** to pull open NDRs from the live TMS sandbox.
3. Open a shipment in **Customer Chat** (or `https://<your-app>.onrender.com/?view=chat`) and test:
   - Reschedule / Address / Prepaid flows.
   - The red **STOP Messages** option button (calls `POST /api/chat/{id}/stop` → `POST /v1/shipments/{awb}/opt-out`).
4. Evaluation hooks are live at:
   - `POST https://<your-app>.onrender.com/api/eval/conversations`
   - `POST https://<your-app>.onrender.com/api/eval/conversations/{id}/messages`

---

## 4. Free-Tier Guidelines & Caveats
- **Ephemeral SQLite disk:** Render's Free tier does not include persistent disks, so `/tmp/dellivery.db` resets whenever the instance restarts or redeploys. For a 5-day pilot demo this is fine (re-sync from TMS with one click); for persistent production storage, switch `DATABASE_PATH` to a free-tier Postgres/Neon/Supabase DB later.
- **Cold starts:** Free Web Services spin down after 15 minutes of inactivity (~30–50s wake-up on the first request).
- **TMS rate limit:** Keep `TMS_RATE_LIMIT_RPM=28` (default) so you stay under the sandbox's 30 req/min/key cap. Sync 1–2 pages (`50–100` NDRs) at a time during demos.
- **Security:** Never commit `.env`, never log `TMS_API_KEY` or `GEMINI_API_KEY`, and set `EVAL_MODE=false` if you expose a public non-evaluation demo.
