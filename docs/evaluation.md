# Dellivery NDR Rescue — Evaluation Report

## 1. Benchmark Setup
We evaluate **two separate datasets** to avoid overfitting claims:

1. **In-Distribution (`data/challenge_pack/sample_conversations.jsonl`):** The **300** supplied pilot-pack conversations (`en` 94, `hinglish` 88, `hi` 69, `ta` 49). Deterministic rules in `backend/app/ai/fallback.py` were iteratively tuned against this set.
2. **Held-Out Out-of-Distribution (`eval/unseen_ambiguous.jsonl`):** **40 brand-new** messy conversations written **after** freezing the rules — packed with typos (`tmrw`, `mrng`, `evng`, `ofc`, `clg`, `b4`, `nvr`), slang, Tanglish/Hinglish code-switching, and indirect wording. **Rules were NOT tuned on this set.**

- **Reference date:** Fixed IST Tuesday (`2026-12-22T12:00+05:30`) so `day_offset` ∈ `{0, 1, 2}` stays within `[today, today+3]` excluding Sundays.
- **Model:** `gemini-3.5-flash-lite` *(note: during live verification, `gemini-2.5-flash` returned HTTP `404` for this API key with Google's message directing migration to `gemini-3.5-flash-lite`)*.
- **Paid-tier rates used for cost reporting:** **$0.30 / 1M input tokens** (`₹25.50 / 1M` at ₹85/USD) and **$2.50 / 1M output tokens** (`₹212.50 / 1M` at ₹85/USD).

---

## 2. Summary Comparison (Actual Measured Runs)

| Dataset | Mode | Passed / Total | Accuracy | Live Gemini Calls | Tokens (In / Out) | Paid-Rate Total Cost | Paid-Rate Cost / Rescue | Unsafe Actions |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **300 Supplied** *(rules tuned here)* | Fallback only | 300 / 300 | **100.00%** | 0 | 0 / 0 | ₹0.00 | ₹0.00 | 0 |
| **40 Unseen** *(held-out)* | Fallback only | 4 / 40 | **10.00%** | 0 | 0 / 0 | ₹0.00 | ₹0.00 | 0 |
| **40 Unseen** *(held-out, unthrottled)* | Hybrid (`gemini-3.5-flash-lite`) | 9 / 40 | **22.50%** | 16 *(38 hit 429/503)* | 5,998 / 753 | ₹0.3130 | ₹0.0522 | 0 |
| **40 Unseen** *(held-out, paced @ 14 RPM)* | **Hybrid (`gemini-3.5-flash-lite`)** | **22 / 40** | **55.00%** | **49** *(0 dropped)* | **18,298 / 2,289** | **₹0.9530** | **₹0.0794** | **0** |

> **Key takeaway:** The 300/300 score reflects clean, in-distribution templates only. On genuinely unseen messy/typo/code-switched messages, deterministic rules collapse to **10.0%** (4/40) and live `gemini-3.5-flash-lite` lifts accuracy to **55.0%** (+45.0 percentage points) with **zero unsafe actions** at **₹0.0794 per rescued shipment**.

---

## 3. Held-Out 40-Case Breakdown (`eval/results/unseen_gemini_hybrid.json`)

| Action | Rules Only | Hybrid (`gemini-3.5-flash-lite`) |
| :--- | :---: | :---: |
| `reattempt` | 1 / 12 | **8 / 12** |
| `prepaid` | 0 / 6 | **4 / 6** |
| `rto` | 0 / 5 | **2 / 5** |
| `address_update` | 0 / 4 | 0 / 4 *(1/1 invalid pincode rejected; 2/4 pincode & landmark matched)* |
| `no_promise` | 0 / 3 | **3 / 3** |
| `redirect` | 1 / 3 | **2 / 3** |
| `close_politely` | 0 / 3 | **1 / 3** |
| `opt_out` | 1 / 3 | 1 / 3 *(see safety guard note below)* |
| `no_reply` | 1 / 1 | **1 / 1** |

| Language | Rules Only | Hybrid (`gemini-3.5-flash-lite`) |
| :--- | :---: | :---: |
| `ta` (Tanglish/Tamil) | 0 / 8 | **7 / 8 (87.5%)** |
| `hi` | 1 / 4 | **3 / 4 (75.0%)** |
| `en` | 2 / 15 | **7 / 15 (46.7%)** |
| `hinglish` | 1 / 13 | **5 / 13 (38.5%)** |

---

## 4. Paid-Rate Cost Per Rescued Shipment (Measured + Projected)

From the **49 live `gemini-3.5-flash-lite` calls** above:
- **Average tokens per call:** `18,298 / 49 = 373.4` input tokens, `2,289 / 49 = 46.7` output tokens.
- **Measured paid-rate cost per Gemini call:** `(373.4 × 25.5 + 46.7 × 212.5) / 1,000,000 =` **₹0.01945 / call** (~1.9 paise).
- **Measured paid-rate cost per rescued shipment (40 unseen cases, 12 rescued):** **`₹0.9530 / 12 =` ₹0.0794 / rescue**.

Projected cost per rescued shipment in production (assuming 2.0 customer turns/shipment and 60% rescue rate = **3.33 turns per rescued shipment**):

| % of turns routed to Gemini | Calls / Rescued Shipment | Paid-Rate Cost / Rescue (INR) | Share of ₹10.00 Cap |
| :---: | :---: | :---: | :---: |
| 10% (mostly templated traffic) | 0.33 | **₹0.0065** | 0.06% |
| 50% (mixed real traffic) | 1.67 | **₹0.0324** | 0.32% |
| 100% (worst case, no rule fast-path) | 3.33 | **₹0.0648** | 0.65% |

Even if **every single turn** called Gemini at paid rates with no rule fast-path, cost stays under **₹0.08 per rescued shipment** — over **125× below** the ₹10.00 finance ceiling and ~2,000× below a ₹150–₹200 RTO freight loss.

---

## 5. Honest Failure Analysis on Held-Out Set
1. **Free-tier RPM throttling (`HTTP 429` / `503`):** Unpaced burst eval triggered 38 fallbacks on `gemini-3.5-flash-lite` (~15 RPM free-tier cap). Adding pacing (`--gemini-rpm 14`) and retry backoff in `GeminiProvider` eliminated all drops (49/49 succeeded).
2. **Privacy vs. address-line extraction (`0/4` exact `line1`):** `mask_for_llm()` redacts raw address text before Gemini calls by legal requirement, so only the local parser extracts `line1`/`landmark`/`pincode`. Conversational prefixes (`"ur rider went to old place."`, `"shifted last week:"`) remained in `line1`.
3. **Safety guard precision/recall tradeoff (`opt_out` 1/3):** `orchestrator.py` blocks LLM-only `STOP` classifications unless `is_stop_request()` also agrees, preventing false opt-outs on abuse containing `"stop"` — at the cost of missing paraphrased opt-outs (`"dont text me again pls"`, `"msgs bhejna bund krdo plz"`).
4. **Confirmation-turn classification:** In `UNS019`, Gemini correctly requested confirmation (`awaiting_confirmation_rto`), then classified `"yes send it back"` as `REFUSAL` instead of `CONFIRM`, re-prompting instead of finalizing RTO.
5. **Relative-date confusion in Hindi (`UNS006`):** `"परसो शाम"` returned `day_offset: 1` instead of `2`.

---

## 6. How to Reproduce
```powershell
# 1. In-distribution 300-row baseline (rules only)
$env:PYTHONIOENCODING="utf-8"
backend\.venv\Scripts\python eval\run_eval.py

# 2. Held-out 40-case baseline (rules only, 0 API calls)
backend\.venv\Scripts\python eval\run_eval.py --dataset eval\unseen_ambiguous.jsonl --out eval\results\unseen_fallback.json

# 3. Held-out 40-case hybrid eval (live Gemini API, paced for free tier)
backend\.venv\Scripts\python eval\run_eval.py --gemini --gemini-rpm 14 --dataset eval\unseen_ambiguous.jsonl --out eval\results\unseen_gemini_hybrid.json

# 4. Upper-bound Always-Gemini benchmark (bypass rule fast-path)
backend\.venv\Scripts\python eval\run_eval.py --gemini --force-llm --gemini-rpm 14 --dataset eval\unseen_ambiguous.jsonl --out eval\results\unseen_gemini_all.json
```
