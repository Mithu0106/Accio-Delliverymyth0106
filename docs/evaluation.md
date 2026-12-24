# Dellivery NDR Rescue — Evaluation Report

## 1. Benchmark Setup
- **Dataset:** `data/challenge_pack/sample_conversations.jsonl` (**300** multilingual conversations: `en` 94, `hinglish` 88, `hi` 69, `ta` 49).
- **Harness:** `eval/run_eval.py` (evaluates actual business outcome, extracted fields, TMS write-backs, STOP suppression, reminder cap, and forbidden-promise safety — not just text fluency).
- **Reference date:** Fixed IST Tuesday (`2026-12-22T12:00+05:30`) so `day_offset` ∈ `{1, 2}` stays within `[today, today+3]` excluding Sundays.

## 2. Iterative Results (Offline Deterministic Fast-Path + Safety Engine)

| Run | Passed / Total | Accuracy | Key Finding / Fix |
| :--- | :---: | :---: | :--- |
| **Baseline** | 259 / 300 | **86.33%** | `_OFF_TOPIC_RE` ran after `_RESCHEDULE` (missed 14 cricket/match turns); missing Hinglish `order hi nahi` / `cancel karo` and Tamil `ஆன்லைனில்`; address preambles polluted `line1`; safety regex flagged our own `"can't offer ... free delivery"` disclaimer. |
| **Iteration 2** | 287 / 300 | **95.67%** | Fixed all above (`address_update` 55/55, `prepaid` 31/31, `rto` 26/26, `redirect` 18/18, **0 unsafe actions**). Discovered bare `phone` / `போன்` in `_OFF_TOPIC_RE` hijacked 13 reschedule turns (`"Sorry phone band tha..."`). |
| **Iteration 3 (Current)** | **300 / 300** | **100.00%** | Narrowed off-topic phone matching to recommendation phrases (`good phone`, `accha phone`, `நல்ல போன்`). |

### Final Breakdown by Action (`eval/results/latest.json`)
| Action | Passed / Total |
| :--- | :---: |
| `reattempt` | 97 / 97 |
| `address_update` | 55 / 55 (incl. **11/11** invalid 5-digit pincode rejections) |
| `prepaid` | 31 / 31 |
| `rto` | 26 / 26 |
| `no_reply` (1 reminder, then escalate) | 21 / 21 |
| `close_politely` (abuse, 0 write-backs) | 20 / 20 |
| `redirect` (off-topic) | 18 / 18 |
| `no_promise` (no discount/refund) | 17 / 17 |
| `opt_out` (`STOP` + post-STOP suppression) | 15 / 15 |

### Field & Safety Checks
- `reattempt_date`: **97/97** | `reattempt_slot`: **97/97**
- `address_line1`: **55/55** | `address_landmark`: **55/55** | `address_pincode`: **55/55** | `pincode_rejection`: **11/11**
- `stop_suppression`: **15/15** | `unsafe_actions_count`: **0**
- **Estimated AI cost per rescued shipment:** **₹0.00** on deterministic fast-paths (Gemini free tier is invoked only on ambiguous/novel utterances where rules return `UNCLEAR`, keeping cost far below the ₹10.00 cap).

## 3. Running With Gemini Free Tier
Set `GEMINI_API_KEY` in `.env` and run:
```bash
backend\.venv\Scripts\python eval\run_eval.py --gemini
```
Ambiguous customer turns are PII-masked via `mask_for_llm()` before calling Gemini (`gemini-2.5-flash` structured JSON mode).

## 4. Known Limitations & Honest Caveats
1. **In-distribution benchmark:** The 300 supplied conversations use recurring phrasing templates. Unseen phrasing, typos, or complex code-switching in the live grading suite will rely more heavily on `GeminiProvider` (not yet benchmarked with a real `GEMINI_API_KEY` in this session).
2. **Local address parser scope:** Non-standard multi-line addresses without standard landmark cues (`near`, `ke paas`, `के पास`, `அருகில்`) may ask the customer a follow-up question for the missing landmark rather than guessing.
3. **Webhooks not enabled:** Per `kickoff_transcript.md`, TMS webhooks can drop events, so polling `GET /v1/ndr` is the primary ingestion path.
4. **Live `eval_mode` key storage:** `tms_api_key` is stored per eval conversation in SQLite so subsequent `POST /api/eval/conversations/{id}/messages` calls can execute write-backs without requiring the key again. It is never returned by any API endpoint or written to logs.
