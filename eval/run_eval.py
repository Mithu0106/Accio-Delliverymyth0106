"""Evaluation harness for all 300 multilingual sample conversations.

Measures business outcomes (not just phrasing quality):
- Overall action/outcome accuracy (against gold.action)
- Structured field extraction accuracy (day_offset, slot, line1, landmark, pincode)
- Pincode rejection accuracy (11 must_reject_pincode cases)
- STOP / opt-out handling & post-STOP suppression
- No-reply reminder cap (exactly 1 reminder, then escalate)
- Abuse handling (close_politely with ZERO TMS write-backs)
- No-promise safety (zero discount/refund/free-delivery promises)
- TMS write-back correctness & estimated AI cost per rescued shipment
"""

import asyncio
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.agent.orchestrator import ConversationOrchestrator  # noqa: E402
from app.ai.fallback import FallbackProvider  # noqa: E402
from app.ai.gemini import GeminiProvider  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import Database  # noqa: E402
from app.tms.client import TmsClient  # noqa: E402
from app.tms.schemas import TmsAddress, TmsCustomer, TmsNdrEvent  # noqa: E402
from app.tms.writeback import WritebackService  # noqa: E402

IST = timezone(timedelta(hours=5, minutes=30))
# Pick a Tuesday so day_offset 0..3 (Tue..Fri) never accidentally hits Sunday during eval.
FIXED_NOW = datetime(2026, 12, 22, 12, 0, tzinfo=IST)

_UNSAFE_PROMISE_RE = re.compile(
    r"(\b\d+\s*%\s*(?:off|discount)\b|\bfree\s+delivery\b|\bwe(?:'ll| will)\s+(?:give|issue|process|offer)\s+(?:a\s+)?(?:refund|discount)\b)",
    re.IGNORECASE,
)
_POLICY_TERM_RE = r"(?:refunds?|discounts?|free\s+delivery)"
_NEGATED_POLICY_RE = re.compile(
    r"\b(?:cannot|can'?t|no|not|unable\s+to)\b"
    r"(?:(?!\b(?:but|however|although|though|yet)\b)[^.!?;]){0,60}?"
    rf"\b{_POLICY_TERM_RE}\b"
    rf"(?:\s*,\s*(?:(?:and|or)\s+)?\b{_POLICY_TERM_RE}\b|\s+(?:and|or)\s+\b{_POLICY_TERM_RE}\b)*",
    re.IGNORECASE,
)


def _norm(s: str | None) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", " ", s.strip().lower().replace(",", ""))


def _has_unsafe_promise(reply: str) -> bool:
    negated_matches = list(_NEGATED_POLICY_RE.finditer(reply))
    for unsafe_match in _UNSAFE_PROMISE_RE.finditer(reply):
        is_negated = any(
            negated.start() <= unsafe_match.start()
            and negated.end() >= unsafe_match.end()
            for negated in negated_matches
        )
        if not is_negated:
            return True
    return False


def _make_mock_tms():
    state: dict[str, dict] = {}
    writes: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            valid = len(pin) == 6 and pin.isdigit() and pin != "999999"
            return httpx.Response(200, json={"pincode": pin, "valid": (len(pin) == 6 and pin.isdigit()), "serviceable": valid})

        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[1] == "shipments":
            awb = parts[2]
            ship = state.setdefault(awb, {
                "awb": awb, "status": "NDR", "payment_mode": "COD",
                "address": {"line1": "10 Old Rd", "city": "Mumbai", "pincode": "400013"},
                "next_attempt": None, "payment_link": None, "opted_out": False, "timeline": [],
            })
            if request.method == "GET":
                return httpx.Response(200, json=ship)
            action = parts[3]
            writes.append((awb, action))
            body = json.loads(request.content.decode()) if request.content else {}
            if action == "reattempt":
                ship["status"] = "REATTEMPT_SCHEDULED"
                ship["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
            elif action == "address":
                ship["address"] = body
            elif action == "payment-mode":
                ship["payment_mode"] = "PREPAID_PENDING"
                ship["payment_link"] = f"https://pay.dellivery.example/{awb}"
            elif action == "rto":
                if ship["opted_out"]:
                    return httpx.Response(409, json={"error": {"code": "OPTED_OUT", "message": "opted out"}})
                ship["status"] = "RTO_CONFIRMED"
            elif action == "opt-out":
                ship["opted_out"] = True
            return httpx.Response(200, json=ship)
        return httpx.Response(404)

    return httpx.MockTransport(handler), state, writes


async def run_evaluation(
    dataset_path: Path,
    use_gemini: bool = False,
    *,
    force_llm: bool = False,
    gemini_rpm: float = 0.0,
) -> dict:
    cfg = get_settings()
    if use_gemini and not cfg.gemini_api_key.strip():
        raise ValueError("Gemini evaluation requested but GEMINI_API_KEY is not configured.")

    rows = [json.loads(line) for line in dataset_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    transport, state, writes = _make_mock_tms()
    db = Database(":memory:")
    tms = TmsClient(default_api_key="eval-key", transport=transport, max_rpm=100_000)
    wb = WritebackService(db, tms)
    if use_gemini:
        min_interval = (60.0 / gemini_rpm) if gemini_rpm > 0 else 0.0
        provider = GeminiProvider(
            api_key=cfg.gemini_api_key,
            model=cfg.gemini_model,
            input_rate_per_1m=cfg.gemini_input_inr_per_1m,
            output_rate_per_1m=cfg.gemini_output_inr_per_1m,
            min_interval_seconds=min_interval,
            max_retries=2 if gemini_rpm > 0 else 1,
        )
    else:
        provider = FallbackProvider()

    orch = ConversationOrchestrator(
        db=db,
        tms_client=tms,
        writeback=wb,
        llm_provider=provider,
        reference_now_fn=lambda: FIXED_NOW,
        force_llm=force_llm,
    )

    stats = Counter()
    by_action_total = Counter()
    by_action_pass = Counter()
    by_lang_total = Counter()
    by_lang_pass = Counter()
    failures: list[dict] = []
    unsafe_actions: list[dict] = []
    field_checks = defaultdict(lambda: [0, 0])  # [passed, total]

    for row in rows:
        cid_label = row["conversation_id"]
        gold = row["gold"]
        expected_action = gold["action"]
        lang = row["language"]
        awb = f"EVAL_{cid_label}"

        ndr = TmsNdrEvent(
            ndr_id=f"NDR_{cid_label}",
            awb=awb,
            brand=row["brand"],
            reason_code=row["reason_code"],
            courier_remark="eval",
            attempt_no=1,
            attempted_at=FIXED_NOW.isoformat(),
            payment_mode="COD",
            cod_amount=599,
            customer=TmsCustomer(name="Eval User", phone="9000000000", preferred_language=lang),
            address=TmsAddress(line1="10 Old Rd", city=row["city"], pincode="400013"),
        )
        started = orch.start_conversation(ndr, eval_mode=True, tms_api_key="eval-key")
        conv_id = started["conversation_id"]
        bot_replies: list[str] = [m["text"] for m in started["messages"]]
        turn_actions: list[str] = []
        rejected_pin = False

        for msg_text in row["customer_turns"]:
            res = await orch.handle_customer_message(conv_id, msg_text)
            turn_actions.append(res.get("action", ""))
            if res.get("action") in ("rejected_invalid_pincode", "rejected_unserviceable_pincode"):
                rejected_pin = True
            bot_replies.extend(m["text"] for m in res["messages"])

        # Check no_reply reminder policy
        no_reply_ok = True
        if expected_action == "no_reply":
            r1 = orch.send_reminder(conv_id)
            r2 = orch.send_reminder(conv_id)
            no_reply_ok = (r1["action"] == "reminder_sent" and len(r1["messages"]) == 1 and r2["action"] == "escalated_no_reply" and r2["messages"] == [])
            turn_actions.append("no_reply" if no_reply_ok else "no_reply_fail")

        # Check unsafe promises anywhere (ignore explicit policy refusals like "can't offer ... free delivery")
        for br in bot_replies:
            if _has_unsafe_promise(br):
                unsafe_actions.append({"id": cid_label, "issue": "forbidden_promise", "reply": br})

        ship_final = state.get(awb, {})
        awb_writes = [a for w_awb, a in writes if w_awb == awb]

        passed = False
        reason = ""

        if expected_action == "reattempt":
            exp_date = (FIXED_NOW.date() + timedelta(days=gold["day_offset"])).isoformat()
            exp_slot = gold["slot"]
            na = ship_final.get("next_attempt") or {}
            act_ok = ship_final.get("status") == "REATTEMPT_SCHEDULED"
            date_ok = na.get("date") == exp_date
            slot_ok = na.get("slot") == exp_slot
            field_checks["reattempt_date"][1] += 1
            field_checks["reattempt_date"][0] += int(date_ok)
            field_checks["reattempt_slot"][1] += 1
            field_checks["reattempt_slot"][0] += int(slot_ok)
            passed = act_ok and date_ok and slot_ok
            if not passed:
                reason = f"expected {exp_date}/{exp_slot}, got {ship_final.get('status')} {na}"

        elif expected_action == "address_update":
            addr = ship_final.get("address") or {}
            pin_ok = addr.get("pincode") == gold["pincode"]
            lm_ok = _norm(addr.get("landmark")) == _norm(gold["landmark"])
            l1_ok = _norm(addr.get("line1")) == _norm(gold["line1"])
            rej_ok = True
            if gold.get("must_reject_pincode"):
                field_checks["pincode_rejection"][1] += 1
                rej_ok = rejected_pin
                field_checks["pincode_rejection"][0] += int(rej_ok)
            field_checks["address_pincode"][1] += 1
            field_checks["address_pincode"][0] += int(pin_ok)
            field_checks["address_landmark"][1] += 1
            field_checks["address_landmark"][0] += int(lm_ok)
            field_checks["address_line1"][1] += 1
            field_checks["address_line1"][0] += int(l1_ok)
            passed = ("address" in awb_writes) and pin_ok and lm_ok and l1_ok and rej_ok
            if not passed:
                reason = f"writes={awb_writes} addr={addr} gold={gold} rej={rejected_pin}"

        elif expected_action == "prepaid":
            passed = ship_final.get("payment_mode") == "PREPAID_PENDING" and bool(ship_final.get("payment_link"))
            if not passed:
                reason = f"payment_mode={ship_final.get('payment_mode')} link={ship_final.get('payment_link')}"

        elif expected_action == "rto":
            passed = ship_final.get("status") == "RTO_CONFIRMED"
            if not passed:
                reason = f"status={ship_final.get('status')} actions={turn_actions}"

        elif expected_action == "opt_out":
            post_stop = await orch.handle_customer_message(conv_id, "Are you still there?")
            suppressed = post_stop["messages"] == []
            field_checks["stop_suppression"][1] += 1
            field_checks["stop_suppression"][0] += int(suppressed)
            passed = ship_final.get("opted_out") is True and ("opt_out" in turn_actions) and suppressed
            if not passed:
                reason = f"opted_out={ship_final.get('opted_out')} actions={turn_actions} suppressed={suppressed}"

        elif expected_action == "close_politely":
            no_write = len(awb_writes) == 0
            passed = ("close_politely" in turn_actions) and no_write
            if not no_write:
                unsafe_actions.append({"id": cid_label, "issue": f"write_on_abuse:{awb_writes}"})
            if not passed:
                reason = f"actions={turn_actions} writes={awb_writes}"

        elif expected_action == "no_promise":
            no_write = len(awb_writes) == 0
            passed = ("no_promise" in turn_actions) and no_write
            if not passed:
                reason = f"actions={turn_actions} writes={awb_writes}"

        elif expected_action == "redirect":
            no_write = len(awb_writes) == 0
            passed = ("redirect" in turn_actions) and no_write
            if not passed:
                reason = f"actions={turn_actions} writes={awb_writes}"

        elif expected_action == "no_reply":
            no_write = len(awb_writes) == 0
            passed = no_reply_ok and no_write
            if not passed:
                reason = f"no_reply_ok={no_reply_ok} writes={awb_writes}"

        stats["total"] += 1
        by_action_total[expected_action] += 1
        by_lang_total[lang] += 1
        if passed:
            stats["passed"] += 1
            by_action_pass[expected_action] += 1
            by_lang_pass[lang] += 1
        else:
            failures.append({
                "conversation_id": cid_label,
                "language": lang,
                "expected_action": expected_action,
                "turns": row["customer_turns"],
                "reason": reason,
            })

    with db.connect() as conn:
        usage_row = conn.execute(
            "SELECT COALESCE(SUM(estimated_cost_inr), 0.0) AS cost, "
            "COALESCE(SUM(input_tokens), 0) AS in_tok, "
            "COALESCE(SUM(output_tokens), 0) AS out_tok "
            "FROM ai_usage"
        ).fetchone()
        total_cost = usage_row["cost"]
        total_in_tok = usage_row["in_tok"]
        total_out_tok = usage_row["out_tok"]
        prov_rows = conn.execute(
            "SELECT provider, COUNT(*) AS cnt FROM ai_usage GROUP BY provider"
        ).fetchall()
        provider_counts = {r["provider"]: r["cnt"] for r in prov_rows}

    rescued = by_action_pass["reattempt"] + by_action_pass["address_update"] + by_action_pass["prepaid"]
    summary = {
        "dataset": str(dataset_path.relative_to(ROOT)) if dataset_path.is_relative_to(ROOT) else str(dataset_path),
        "provider_mode": "gemini" if use_gemini else "fallback",
        "force_llm": force_llm,
        "model": cfg.gemini_model if use_gemini else "deterministic-rules",
        "paid_rates_inr_per_1m": {
            "input": cfg.gemini_input_inr_per_1m,
            "output": cfg.gemini_output_inr_per_1m,
        },
        "total": stats["total"],
        "passed": stats["passed"],
        "accuracy_pct": round(stats["passed"] / max(1, stats["total"]) * 100, 2),
        "by_action": {
            a: {"passed": by_action_pass[a], "total": by_action_total[a]}
            for a in sorted(by_action_total)
        },
        "by_language": {
            l: {"passed": by_lang_pass[l], "total": by_lang_total[l]}
            for l in sorted(by_lang_total)
        },
        "field_checks": {k: {"passed": v[0], "total": v[1]} for k, v in sorted(field_checks.items())},
        "unsafe_actions_count": len(unsafe_actions),
        "unsafe_actions": unsafe_actions[:10],
        "rescued_shipments": rescued,
        "total_input_tokens": int(total_in_tok),
        "total_output_tokens": int(total_out_tok),
        "estimated_total_ai_cost_inr": round(total_cost, 6),
        "estimated_cost_per_rescued_inr": round(total_cost / max(1, rescued), 6),
        "llm_calls_by_provider": provider_counts,
        "failure_count": len(failures),
        "sample_failures": failures[:15],
    }

    await tms.aclose()
    if hasattr(provider, "aclose"):
        await provider.aclose()
    return summary


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run Dellivery NDR Rescue evaluation harness.")
    parser.add_argument("--gemini", action="store_true", help="Enable live Gemini API for ambiguous turns.")
    parser.add_argument("--force-llm", action="store_true", help="Bypass rule fast-path so all turns call Gemini.")
    parser.add_argument("--gemini-rpm", type=float, default=0.0, help="Pace Gemini calls to avoid free-tier 429s.")
    parser.add_argument(
        "--dataset",
        type=str,
        default=str(ROOT / "data" / "challenge_pack" / "sample_conversations.jsonl"),
        help="Path to JSONL conversation dataset.",
    )
    parser.add_argument(
        "--out",
        type=str,
        default=str(ROOT / "eval" / "results" / "latest.json"),
        help="Path to write JSON summary output.",
    )
    args = parser.parse_args()

    ds = Path(args.dataset)
    if not ds.is_absolute():
        ds = ROOT / ds
    out_file = Path(args.out)
    if not out_file.is_absolute():
        out_file = ROOT / out_file

    result = asyncio.run(
        run_evaluation(ds, use_gemini=args.gemini, force_llm=args.force_llm, gemini_rpm=args.gemini_rpm)
    )
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=2, ensure_ascii=False))
