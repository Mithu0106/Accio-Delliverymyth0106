# Dellivery — AI-Powered NDR Rescue System

A production-minded, **₹0-budget** prototype that contacts COD failed-delivery (NDR) customers via web chat in **English, Hindi, Hinglish, and Tamil**, validates every business rule deterministically in Python, writes safe idempotent updates back to the Dellivery TMS sandbox, and gives operations staff a real-time dashboard with human takeover.
# Dellivery NDR Rescue

**Live demo:** https://dellivery-ndr-rescue-tmf6.onrender.com
(Free hosting: the first request may take 50 seconds or more.)

## The problem

About 18% of COD orders fail on the first delivery attempt. Each return-to-origin (RTO) costs the brand ₹150–200. The agent contacts the customer, fixes the problem and writes the result to the transport management system (TMS).

## What it does

- Chats in English, Hinglish, Hindi and Tamil
- Reschedules delivery (today to +3 days IST, no Sundays)
- Corrects addresses after checking the pincode
- Switches COD to prepaid, or confirms RTO
- Sends one reminder, then escalates to the ops team
- Honours `STOP`, and lets staff take over a chat

## Architecture

```mermaid
flowchart LR
    Chat[Customer chat] --> API[FastAPI]
    Ops[Ops console] --> API
    API --> Orch[State machine]
    Orch --> Mask[PII masking] --> Rules[Rules]
    Rules -->|unclear only| LLM[Gemini or fallback]
    Orch --> WB[Write-back outbox] --> TMS[TMS sandbox]
    Orch --> DB[(SQLite)]
```

| Design choice | Reason |
|---|---|
| The LLM only extracts structured data; Python takes actions | The model cannot call the TMS or invent offers |
| Rules run before the LLM | Simple replies cost nothing and are predictable |
| Confirm before writing | Avoids acting on a misunderstanding |
| Idempotency key, outbox and read-back check | Guards against double-booking when a response is lost |
| Rate limiter per API key | Stays under the TMS limit of 30 requests per minute |

## Privacy and safety

- Phone numbers, emails, UPI IDs, pincodes and addresses are masked before any Gemini call.
- Logs redact API keys, tokens and phone numbers.
- Outgoing replies are checked for refund, discount and free-delivery promises.
- Opted-out customers receive no further messages.

## Setup

**Stack:** Python, FastAPI, HTTPX, SQLite, React, Vite, Gemini API.

Set `GEMINI_API_KEY` in `.env` (never commit this file).

<!-- TODO: add your install and run commands, and the env flag that enables the eval endpoints -->

## Test hooks

| Endpoint | Body |
|---|---|
| `POST /api/eval/conversations` | `{"awb", "tms_api_key"}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` |

## Evaluation

```bash
backend\.venv\Scripts\python eval\run_eval.py
```

The rules-only engine passes 300/300 supplied sample conversations (first run: 259/300). GEMINI tested on ambiguous messages 

**Read this score with care:** the rules were tuned on these same samples, and Gemini was tested with a real key on unseen messages .

## Known limitations

- Prototype only, not for real users.
- SQLite on a free host can lose data on restart or redeploy. Production would use a hosted database.
- Unusual address formats may need a follow-up question.
- TMS webhooks are not used; the app relies on polling.
- No voice calls or real WhatsApp integration.

## Documentation
- [docs/discovery.md](docs/discovery.md) — requirements, verified TMS schemas, dataset stats, and risks (≤2 pages)
- [docs/architecture.md](docs/architecture.md) — system architecture, decisions, data model, and privacy controls
- [docs/evaluation.md](docs/evaluation.md) — 300-conversation evaluation report and known limitations
- [docs/deploy_render.md](docs/deploy_render.md) — Render free-tier deployment steps and guidelines

## Tech Stack
- **Backend:** Python 3.13, FastAPI, HTTPX, Pydantic v2, SQLite (WAL), Pytest
- **AI:** `LLMProvider` interface supporting **Gemini free tier** (structured JSON) + deterministic multilingual fallback
- **Frontend:** React 18, TypeScript, Vite

## Setup & Configuration

1. **Copy environment template:**
   ```powershell
   Copy-Item .env.example .env
   ```
   Fill in `TMS_API_KEY` (create one via `POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants` with `{"name": "your-team"}`) and `GEMINI_API_KEY` (free tier). Keep `EVAL_MODE=true` for evaluation hooks.

2. **Install backend dependencies:**
   ```powershell
   python -m venv backend\.venv
   backend\.venv\Scripts\python -m pip install -r backend\requirements.txt
   ```

3. **Install frontend dependencies:**
   ```powershell
   Push-Location frontend
   npm install
   Pop-Location
   ```

## Running Locally

**Backend (port 8000):**
```powershell
$env:PYTHONPATH="backend"
backend\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

**Frontend (port 5173):**
```powershell
Push-Location frontend
npm run dev
Pop-Location
```

Open `http://localhost:5173` for the **Operations Dashboard** and **Customer Chat** (or `http://localhost:5173/?view=chat` directly for customer chat).

## Key API Endpoints

### Required Evaluation Hooks (gated by `EVAL_MODE=true`)
- `POST /api/eval/conversations`
  - Request: `{"awb": "...", "tms_api_key": "..."}`
  - Response: `{"conversation_id": "...", "messages": [{"text": "..."}]}`
- `POST /api/eval/conversations/{id}/messages`
  - Request: `{"text": "..."}`
  - Response: `{"messages": [{"text": "..."}]}` *(returned only after processing and TMS write-back complete)*

### Customer Chat & Operations
- `GET /health`
- `POST /api/chat/start` • `GET /api/chat/{id}` • `POST /api/chat/{id}/messages` • `POST /api/chat/{id}/reminder`
- `GET /api/ops/shipments` • `GET /api/ops/shipments/{awb}` • `GET /api/ops/metrics`
- `POST /api/ops/sync-ndrs` • `POST /api/ops/conversations/{id}/takeover` • `POST /api/ops/conversations/{id}/reply`

## Testing & Evaluation

```powershell
# Automated unit & API contract tests
$env:PYTHONPATH="backend"
backend\.venv\Scripts\python -m pytest -v

# 300-conversation evaluation harness (offline fallback)
$env:PYTHONIOENCODING="utf-8"
backend\.venv\Scripts\python eval\run_eval.py

# 300-conversation evaluation harness with Gemini free tier (requires GEMINI_API_KEY in .env)
backend\.venv\Scripts\python eval\run_eval.py --gemini

# Frontend type-check & production build
Push-Location frontend; npm run build; Pop-Location
```

## Safety & Privacy Guarantees
- `STOP` is checked before normal conversation logic and blocks both automated and ops messages permanently.
- Abuse phrases containing `"stop"` (e.g., *"stop wasting my time"*) close politely with **zero** TMS write-backs instead of triggering opt-out.
- Raw phone numbers, emails, UPI IDs, pincodes, and addresses are masked before any Gemini call; addresses are extracted locally and validated via `GET /v1/pincodes/{pincode}`.
- All TMS writes use a SQLite write-ahead outbox, deterministic `Idempotency-Key`, and `GET /v1/shipments/{awb}` recovery/verification so lost responses cannot double-book a shipment.
- `SensitiveDataFilter` redacts `Bearer` tokens, API keys, and phone numbers from application logs.
