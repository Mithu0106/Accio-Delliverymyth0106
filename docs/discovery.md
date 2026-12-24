# Dellivery NDR Rescue Pilot — Discovery Summary

## 1. Business Context & Success Targets
- **Problem:** ~18% of COD shipments fail on attempt 1. A 40-person NDR desk in Gurugram reaches ~35% of customers manually, often after RTO initiation.
- **Unit Economics:** Each RTO costs brands **INR 150–200** in two-way freight. AI operating cost must stay **below INR 10 per rescued shipment**.
- **Pilot Targets (4 weeks):** RTO rate **31% → <24%**, re-attempt success **>70%**, median resolution time **<2 hours** (reach customer within **30 minutes**).
- **Budget:** INR 0 prototype — web chat (no Twilio/WhatsApp), Gemini free tier behind a replaceable `LLMProvider`, FastAPI + SQLite + React/Vite.

## 2. Hard Constraints & Policy Rules
- **Languages:** English, Hindi (Devanagari), Hinglish (Roman script), Tamil.
- **Resolutions:** Re-attempt (today to +3 days **IST**, excluding Sundays; slots `morning`, `afternoon`, `evening`), Address correction (house/street, landmark, TMS-verified pincode), COD → Prepaid (TMS-generated payment link).
- **Safety & Legal:**
  - `STOP` takes priority over all flows → call `/opt-out`, persist permanently, confirm once, send no further messages.
  - Never send raw customer phone numbers or addresses to third-party AI logs; never log API keys or `Authorization` headers.
  - Never promise refunds, discounts, or free delivery.
  - Abuse (`close_politely`) → end politely, no argument, **no TMS write-back**, escalate to ops.
  - Customer denies order → clarify once; if confirmed, mark RTO.
  - No reply → **one reminder only**, then escalate to ops.
  - Operations staff must view all conversations and take over any thread.

## 3. Verified TMS Sandbox Contract
**Base URL:** `https://d2fx6o52qv8n2b.cloudfront.net` | **Auth:** `Authorization: Bearer <key>` | **Limit:** 30 req/min/key (`429` + `Retry-After`) | **Reliability:** flaky `5xx`; poll `GET /v1/ndr` (webhooks may drop events). Writes accept `Idempotency-Key`.

| Endpoint | Verified Behavior & Key Schema Fields |
| :--- | :--- |
| `POST /v1/sandbox/tenants` | `201`: `{tenant_id, api_key, ndr_events: 2000}` |
| `POST /v1/sandbox/ndr` | `201`: Creates a fresh NDR (`reason_code`, `language`, `customer_name`) for testing |
| `GET /v1/ndr?status=open\|closed&page=1&per_page=50` | `200`: `{data: [...], page, per_page, total, next_page}`; `?awb=` fetches one (adds `status`) |
| `GET /v1/shipments/{awb}` | `200`: `{awb, brand, status, payment_mode, cod_amount, address, next_attempt, opted_out, payment_link?, timeline[]}` |
| `GET /v1/pincodes/{pincode}` | Always `200`: `{pincode, valid, serviceable}` — must check booleans, not HTTP status |
| `POST /v1/shipments/{awb}/reattempt` | `{date, slot, note}` → `200` with `status: "REATTEMPT_SCHEDULED"`, idempotent with same key; `422 BAD_DATE` |
| `POST /v1/shipments/{awb}/address` | `{line1, landmark, city, pincode}` → `200` (`status` stays `"NDR"`); `422 NOT_SERVICEABLE` |
| `POST /v1/shipments/{awb}/payment-mode` | `{"mode": "prepaid"}` → `200` with `payment_mode: "PREPAID_PENDING"` + `payment_link` (`status` stays `"NDR"`) |
| `POST /v1/shipments/{awb}/rto` | `{reason}` → `200` with `status: "RTO_CONFIRMED"`; `409 OPTED_OUT` after opt-out |
| `POST /v1/shipments/{awb}/opt-out` | `{}` → `200` with `opted_out: true` |
| `POST /v1/webhooks` | `{url}` — optional supplement only (drops events per kickoff call) |

## 4. Dataset Analysis
- **`ndr_events.jsonl` (2,000 rows, unique AWBs, 100% COD, ₹199–₹1,649):**
  - Reasons: `CUSTOMER_NOT_REACHABLE` (757), `ADDRESS_ISSUE` (462), `FUTURE_DELIVERY_REQUESTED` (270), `CUSTOMER_REFUSED` (266), `COD_NOT_READY` (245).
  - `preferred_language`: `hi` (675), `null` (613), `en` (452), `ta` (260). Language must also be detected from chat text.
  - Sub-signals in `courier_remark`: `Customer says not ordered` (130), `Refused at door` (136), `Pincode mismatch` (176), `Address incomplete` (151), `Could not locate` (135).
- **`sample_conversations.jsonl` (300 rows: `en` 94, `hinglish` 88, `hi` 69, `ta` 49):**
  - Gold actions: `reattempt` (97), `address_update` (55, incl. **11 invalid 5-digit pincodes**), `prepaid` (31), `rto` (26), `no_reply` (21), `close_politely` (20), `redirect` (18), `no_promise` (17), `opt_out` (15).
  - **Key pattern 1:** Every write-back conversation ends with a confirmation turn (`"Yes, correct"`, `"Haan sahi hai"`, `"हाँ, सही है"`, `"ஆம், சரி"`). Summarize and confirm *before* writing to TMS.
  - **Key pattern 2:** Abuse messages can contain the word `"stop"` (e.g. `"stop wasting my time"`). Use strict opt-out matching to avoid false `/opt-out` calls.

## 5. Key Risks & Mitigations
| Risk | Mitigation |
| :--- | :--- |
| Double-booked re-attempt on lost write response | SQLite outbox + deterministic `Idempotency-Key` + `GET /v1/shipments/{awb}` verification before retry or confirmation |
| 30 req/min rate limit per key | Per-key async limiter, `429 Retry-After` backoff, SQLite caching of NDR/pincode reads |
| Unserviceable pincodes return HTTP `200` | Require `valid is True and serviceable is True` before `POST /address` |
| PII / API key leakage to AI or logs | Pre-LLM PII masking + structured-only JSON extraction + log redaction filter |
| Gemini free-tier quota exhaustion | Deterministic fast-paths + compact prompts + replaceable `LLMProvider` fallback |
| Missed `no_promise` / `redirect` behaviors | Model both explicitly alongside the 8 core intents; template-first multilingual replies |
