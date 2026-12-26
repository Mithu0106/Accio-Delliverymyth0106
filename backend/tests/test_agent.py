"""Tests for PII masking, IST/Sunday validators, STOP safety, and full agent flows."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.agent.orchestrator import ConversationOrchestrator
from app.agent.validators import is_stop_request, resolve_reattempt_date, sanitize_outbound_reply
from app.ai.fallback import FallbackProvider
from app.ai.pii import mask_for_llm, mask_phone
from app.db import Database
from app.tms.client import TmsClient
from app.tms.schemas import TmsAddress, TmsCustomer, TmsNdrEvent
from app.tms.writeback import WritebackService

IST = timezone(timedelta(hours=5, minutes=30))
FIXED_TUE = datetime(2026, 12, 22, 12, 0, tzinfo=IST)  # Tuesday


def _sample_ndr(awb="DLV100", reason="CUSTOMER_NOT_REACHABLE", lang="en") -> TmsNdrEvent:
    return TmsNdrEvent(
        ndr_id="NDR1",
        awb=awb,
        brand="Bewakoof",
        reason_code=reason,
        courier_remark="test",
        attempt_no=1,
        attempted_at="2026-12-22T06:00:00Z",
        payment_mode="COD",
        cod_amount=599,
        customer=TmsCustomer(name="Test Customer", phone="9876543210", preferred_language=lang),
        address=TmsAddress(line1="10 Old Road", city="Pune", pincode="411001"),
    )


def _mock_tms_transport():
    state = {"shipments": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            if pin == "999999":
                return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": False})
            valid = len(pin) == 6 and pin.isdigit()
            return httpx.Response(200, json={"pincode": pin, "valid": valid, "serviceable": valid})

        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[1] == "shipments":
            awb = parts[2]
            ship = state["shipments"].setdefault(awb, {
                "awb": awb, "status": "NDR", "payment_mode": "COD",
                "address": {"line1": "10 Old Road", "city": "Pune", "pincode": "411001"},
                "next_attempt": None, "payment_link": None,
                "opted_out": awb == "DLV_REMOTE_OPTOUT", "timeline": [],
            })
            if request.method == "GET":
                return httpx.Response(200, json=ship)
            action = parts[3]
            body = httpx.Response(200).json() if not request.content else __import__("json").loads(request.content.decode())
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

    return httpx.MockTransport(handler), state


def _make_orch(transport):
    db = Database(":memory:")
    client = TmsClient(default_api_key="eval-k", transport=transport)
    wb = WritebackService(db, client)
    orch = ConversationOrchestrator(
        db=db,
        tms_client=client,
        writeback=wb,
        llm_provider=FallbackProvider(),
        reference_now_fn=lambda: FIXED_TUE,
    )
    return orch, client, db


def test_pii_masking_hides_phones_and_addresses():
    assert mask_phone("9167021521") == "******1521"
    masked = mask_for_llm("Call me on 9876543210, email a@b.com")
    assert "9876543210" not in masked
    assert "a@b.com" not in masked
    assert mask_for_llm("Flat 302, Shanti Apartments, near SBI ATM, pincode 560038") == "[ADDRESS_UPDATE_DETAILS_REDACTED]"


def test_stop_phrase_does_not_trigger_on_abuse():
    assert is_stop_request("STOP") is True
    assert is_stop_request("stop bhejna band karo") is True
    assert is_stop_request("நிறுத்து") is True
    assert is_stop_request("You people are useless idiots, stop wasting my time") is False


def test_return_the_order_triggers_refusal():
    from app.ai.fallback import rule_extract
    from app.agent.intents import Intent
    for phrase in ("return the order", "return this order", "cancel the order", "send it back"):
        assert rule_extract(phrase, language_hint="en").intent == Intent.REFUSAL


def test_ist_date_and_sunday_validation():
    # Fixed reference: Tue 2026-12-22
    d, err = resolve_reattempt_date(day_offset=2, reference_now=FIXED_TUE)
    assert err is None and d.isoformat() == "2026-12-24"
    # Out of range (> +3)
    _, err = resolve_reattempt_date(day_offset=4, reference_now=FIXED_TUE)
    assert err is not None
    # Sunday (Fri 2026-12-25 + 2 = Sun 2026-12-27)
    fri = datetime(2026, 12, 25, 10, 0, tzinfo=IST)
    _, err = resolve_reattempt_date(day_offset=2, reference_now=fri)
    assert err and "Sunday" in err


def test_outbound_policy_sanitizer_blocks_discounts():
    safe = sanitize_outbound_reply("Sure, we'll give you 20% discount to accept.")
    assert "20%" not in safe
    assert "cannot offer" in safe.lower()


@pytest.mark.asyncio
async def test_stop_calls_opt_out_and_suppresses_all_future_messages():
    transport, state = _mock_tms_transport()
    orch, client, _ = _make_orch(transport)
    try:
        started = orch.start_conversation(_sample_ndr("DLV_STOP"), eval_mode=True, tms_api_key="eval-k")
        cid = started["conversation_id"]
        r1 = await orch.handle_customer_message(cid, "STOP")
        assert r1["action"] == "opt_out"
        assert len(r1["messages"]) == 1
        assert state["shipments"]["DLV_STOP"]["opted_out"] is True

        # Subsequent customer message & reminder must be completely suppressed.
        r2 = await orch.handle_customer_message(cid, "Actually deliver tomorrow morning")
        assert r2["messages"] == []
        r3 = orch.send_reminder(cid)
        assert r3["messages"] == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_abuse_closes_politely_with_no_writeback():
    transport, state = _mock_tms_transport()
    orch, client, _ = _make_orch(transport)
    try:
        cid = orch.start_conversation(_sample_ndr("DLV_AB"), eval_mode=True, tms_api_key="eval-k")["conversation_id"]
        res = await orch.handle_customer_message(cid, "You people are useless idiots, stop wasting my time")
        assert res["action"] == "close_politely"
        assert "DLV_AB" not in state["shipments"]  # ZERO TMS write-back!
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_tms_opt_out_conflict_suppresses_future_conversations():
    transport, state = _mock_tms_transport()
    orch, client, db = _make_orch(transport)
    try:
        cid = orch.start_conversation(
            _sample_ndr("DLV_REMOTE_OPTOUT"), eval_mode=True, tms_api_key="eval-k"
        )["conversation_id"]
        await orch.handle_customer_message(cid, "I never ordered this. Cancel it.")
        result = await orch.handle_customer_message(cid, "Yes, correct")

        assert result == {"messages": [], "action": "suppressed_opted_out"}
        assert state["shipments"]["DLV_REMOTE_OPTOUT"]["opted_out"] is True
        with db.connect() as conn:
            shipment = conn.execute(
                "SELECT opted_out FROM shipments WHERE awb = ?", ("DLV_REMOTE_OPTOUT",)
            ).fetchone()
            opt_out = conn.execute(
                "SELECT reason, tms_synced FROM opt_outs WHERE awb = ?",
                ("DLV_REMOTE_OPTOUT",),
            ).fetchone()
        assert shipment["opted_out"] == 1
        assert opt_out["reason"] == "tms_opted_out"
        assert opt_out["tms_synced"] == 1

        new_conversation = orch.start_conversation(
            _sample_ndr("DLV_REMOTE_OPTOUT"), eval_mode=True, tms_api_key="eval-k"
        )
        assert new_conversation["messages"] == []
        assert new_conversation["conversation_id"] != cid
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_address_rejects_5digit_pincode_then_accepts_confirmed_6digit():
    transport, state = _mock_tms_transport()
    orch, client, _ = _make_orch(transport)
    try:
        cid = orch.start_conversation(_sample_ndr("DLV_ADDR", reason="ADDRESS_ISSUE", lang="hinglish"), eval_mode=True, tms_api_key="eval-k")["conversation_id"]
        r1 = await orch.handle_customer_message(
            cid, "Address galat hai. Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, pincode 41102"
        )
        assert r1["action"] == "rejected_invalid_pincode"
        assert "41102" in r1["messages"][0]["text"]

        r2 = await orch.handle_customer_message(cid, "Sorry, 411021 hai")
        assert r2["action"] == "awaiting_confirmation_address"

        r3 = await orch.handle_customer_message(cid, "Haan sahi hai")
        assert r3["action"] == "address_update"
        assert state["shipments"]["DLV_ADDR"]["address"]["pincode"] == "411021"
        assert state["shipments"]["DLV_ADDR"]["address"]["landmark"] == "SBI ATM"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_prepaid_and_rto_and_single_reminder():
    transport, state = _mock_tms_transport()
    orch, client, _ = _make_orch(transport)
    try:
        # Prepaid
        c1 = orch.start_conversation(_sample_ndr("DLV_PP", reason="COD_NOT_READY", lang="hi"), eval_mode=True, tms_api_key="eval-k")["conversation_id"]
        await orch.handle_customer_message(c1, "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?")
        r_pp = await orch.handle_customer_message(c1, "हाँ, सही है")
        assert r_pp["action"] == "prepaid"
        assert "pay.dellivery.example/DLV_PP" in r_pp["messages"][0]["text"]

        # Denies order -> clarify once -> confirm RTO
        c2 = orch.start_conversation(_sample_ndr("DLV_RTO", reason="CUSTOMER_REFUSED"), eval_mode=True, tms_api_key="eval-k")["conversation_id"]
        r_clarify = await orch.handle_customer_message(c2, "I never ordered this. Cancel it.")
        assert r_clarify["action"] == "awaiting_confirmation_rto"
        r_rto = await orch.handle_customer_message(c2, "Yes, correct")
        assert r_rto["action"] == "rto"
        assert state["shipments"]["DLV_RTO"]["status"] == "RTO_CONFIRMED"

        # Single reminder then escalate
        c3 = orch.start_conversation(_sample_ndr("DLV_NR"), eval_mode=True, tms_api_key="eval-k")["conversation_id"]
        rem1 = orch.send_reminder(c3)
        assert rem1["action"] == "reminder_sent"
        assert len(rem1["messages"]) == 1
        rem2 = orch.send_reminder(c3)
        assert rem2["action"] == "escalated_no_reply"
        assert rem2["messages"] == []
    finally:
        await client.aclose()
