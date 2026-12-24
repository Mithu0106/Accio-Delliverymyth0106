# Dellivery NDR Rescue — Architecture

## 1. System Overview
A single-process modular monolith keeps the prototype simple, reliable, and INR 0 to run:

```mermaid
flowchart LR
    ChatUI["Customer Web Chat (React + Vite)"] --> API["FastAPI Backend"]
    OpsUI["Operations Dashboard (React + Vite)"] --> API
    Eval["Eval Harness / Grader (/api/eval/conversations*)"] --> API

    API --> Orch["Conversation Orchestrator (Deterministic State Machine)"]
    Orch --> PII["PII Masker (phones / emails / UPI / addresses)"]
    PII --> FastPath["Rule Fast-Path (en / hi / hinglish / ta)"]
    FastPath -->|ambiguous turns only| LLM["LLMProvider Interface"]
    LLM --> Gemini["Gemini Free Tier (JSON Schema)"]
    LLM --> Fallback["Deterministic FallbackProvider"]

    Orch --> WB["WritebackService (SQLite Outbox + GET Verify)"]
    WB --> TMS["TmsClient (HTTPX, <=28 RPM/key, 5xx Retry)"]
    TMS --> LiveTMS["Dellivery TMS Sandbox"]
    Orch --> DB["SQLite (WAL): shipments, conversations, outbox, opt_outs, ai_usage"]
```

## 2. Major Design Decisions

| Decision | Why |
| :--- | :--- |
| **LLM extracts JSON; Python owns execution** | Prevents hallucinated refund/discount promises, guarantees IST date/Sunday/pincode rules, and prevents arbitrary TMS tool calls. |
| **Rule fast-path before Gemini** | Unambiguous turns (`STOP`, abuse, confirmations, slots, local address extraction) run at INR 0 and 0ms LLM latency; Gemini free tier handles nuanced/ambiguous utterances behind `LLMProvider`. |
| **Local address extraction + `mask_for_llm()`** | Satisfies the legal rule against sending raw phone numbers or addresses to third-party AI logs. Addresses are parsed locally and validated directly against `GET /v1/pincodes/{pincode}`. |
| **Explicit confirmation turn before write-back** | Matches all multi-turn write-back conversations in the 300-row dataset and enforces Ritu's confirm-once rule for order denial (`RTO`). |
| **SQLite outbox + deterministic `Idempotency-Key` + GET verify** | Prevents double-booking re-attempts on transient `5xx` or lost HTTP responses. On transport timeout, `WritebackService` calls `GET /v1/shipments/{awb}` before retrying or confirming. |
| **Per-API-key sliding-window rate limiter** | Supports dynamic `tms_api_key` values passed in `/api/eval/conversations` while staying below 30 req/min/key and honoring `429 Retry-After`. |
| **Template-first multilingual replies** | Deterministic `en` / `hi` / `hinglish` / `ta` replies eliminate policy drift and keep AI cost far below the INR 10/rescued-shipment cap. |
| **Strict `STOP` matching + persistent `opt_outs` table** | Full-message/phrase regex avoids false opt-outs on abusive text containing `"stop"` (e.g., *"stop wasting my time"*). Once opted out, automated and ops replies are blocked. |

## 3. Data Model (SQLite WAL)
- `shipments` — cached NDR state, masked phone (`******1521`), TMS status, resolution metrics.
- `conversations` — language, state machine stage, pending action/payload, `reminder_sent`, `human_takeover`, `opted_out`.
- `messages` — full audit thread (`bot`, `customer`, `ops`) with detected intent.
- `pending_writes` — write-ahead outbox keyed by deterministic `idempotency_key` (`pending` → `succeeded` / `verified` / `failed`).
- `opt_outs` — permanent `STOP` ledger with `tms_synced` flag.
- `pincode_cache` — caches `GET /v1/pincodes/{pincode}` results to save TMS quota.
- `timeline_events` — chronological audit trail (`DELIVERY_FAILED`, `CONVERSATION_STARTED`, `REMINDER_SENT`, `WRITEBACK_*`, `ESCALATED_TO_OPS`, `HUMAN_TAKEOVER_*`).
- `ai_usage` — provider/model token counts and estimated INR cost per call.

## 4. Safety & Privacy Controls
- `SensitiveDataFilter` redacts `Bearer` tokens, API keys, and 10-digit Indian phone numbers from logs.
- `mask_for_llm()` strips phone numbers, emails, UPI IDs, pincodes, and address lines before calling Gemini.
- `sanitize_outbound_reply()` blocks forbidden discount/refund/free-delivery promises as defense in depth.
- `human_takeover` pauses automated responses immediately while keeping the `STOP` safety gate active.
- `tms_api_key` from evaluation requests is never returned in API responses or written to logs.
