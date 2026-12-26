"""Single conversation agent with deterministic business logic and safe TMS write-back.

Design principle:
- Python owns ALL gates (STOP, opt-out, takeover, dates, Sundays, pincodes, confirmation, TMS writes).
- PII is masked before any LLM call; raw addresses and phones never leave the machine.
- Unambiguous turns take deterministic rule fast-paths (₹0); ambiguous turns call Gemini.
"""

import json
import logging
import uuid
from datetime import datetime
from typing import Any

from app.agent import templates as tpl
from app.agent.intents import ExtractedTurn, Intent
from app.agent.validators import (
    detect_language,
    extract_address_fields,
    is_stop_request,
    next_valid_dates,
    resolve_reattempt_date,
    validate_slot,
)
from app.ai.fallback import rule_extract
from app.ai.pii import mask_for_llm, mask_phone, redact_pii_text
from app.ai.provider import LLMProvider, LLMUsage
from app.db import Database, utc_now_iso
from app.tms.client import TmsClient, TmsConflictError, TmsError, TmsValidationError
from app.tms.schemas import TmsNdrEvent
from app.tms.writeback import WritebackService

logger = logging.getLogger(__name__)


class ConversationOrchestrator:
    def __init__(
        self,
        *,
        db: Database,
        tms_client: TmsClient,
        writeback: WritebackService,
        llm_provider: LLMProvider,
        reference_now_fn=None,
        force_llm: bool = False,
    ):
        self.db = db
        self.tms_client = tms_client
        self.writeback = writeback
        self.llm_provider = llm_provider
        self._now_fn = reference_now_fn
        self.force_llm = force_llm

    def _ref_now(self) -> datetime | None:
        return self._now_fn() if self._now_fn else None

    def upsert_shipment_from_ndr(self, ndr: TmsNdrEvent) -> None:
        now = utc_now_iso()
        lang = ndr.customer.preferred_language or "en"
        if lang not in {"en", "hi", "hinglish", "ta"}:
            lang = "en"
        masked_ph = mask_phone(ndr.customer.phone)
        with self.db.connect() as conn:
            existing = conn.execute("SELECT awb, opted_out FROM shipments WHERE awb = ?", (ndr.awb,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE shipments
                    SET ndr_id = ?, brand = ?, reason_code = ?, courier_remark = ?,
                        attempt_no = ?, attempted_at = ?, cod_amount = ?, updated_at = ?
                    WHERE awb = ?
                    """,
                    (
                        ndr.ndr_id, ndr.brand, ndr.reason_code, ndr.courier_remark,
                        ndr.attempt_no, ndr.attempted_at, ndr.cod_amount, now, ndr.awb,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO shipments (
                        awb, ndr_id, brand, reason_code, courier_remark, attempt_no, attempted_at,
                        payment_mode, cod_amount, customer_name, customer_phone_masked, preferred_language,
                        address_line1, address_landmark, address_city, address_pincode,
                        tms_status, opted_out, raw_items_json, resolution_status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'NDR', 0, ?, 'open', ?, ?)
                    """,
                    (
                        ndr.awb, ndr.ndr_id, ndr.brand, ndr.reason_code, ndr.courier_remark,
                        ndr.attempt_no, ndr.attempted_at, ndr.payment_mode, ndr.cod_amount,
                        ndr.customer.name, masked_ph, lang,
                        ndr.address.line1, ndr.address.landmark, ndr.address.city, ndr.address.pincode,
                        json.dumps([i.model_dump() for i in ndr.items]), now, now,
                    ),
                )
                conn.execute(
                    "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, 'DELIVERY_FAILED', ?, 'tms', ?)",
                    (ndr.awb, f"{ndr.reason_code}: {ndr.courier_remark or ''}".strip(": "), ndr.attempted_at),
                )

    def start_conversation(
        self,
        ndr: TmsNdrEvent,
        *,
        eval_mode: bool = False,
        tms_api_key: str | None = None,
        language_override: str | None = None,
    ) -> dict[str, Any]:
        """Persist shipment + conversation and produce the initial outbound message."""
        self.upsert_shipment_from_ndr(ndr)
        lang = language_override or ndr.customer.preferred_language or "en"
        if lang not in {"en", "hi", "hinglish", "ta"}:
            lang = "en"

        # Respect permanent opt-out even when a new conversation is requested.
        with self.db.connect() as conn:
            opt_row = conn.execute("SELECT awb FROM opt_outs WHERE awb = ?", (ndr.awb,)).fetchone()
            ship_row = conn.execute("SELECT opted_out FROM shipments WHERE awb = ?", (ndr.awb,)).fetchone()
            is_opted_out = bool(opt_row) or bool(ship_row and ship_row["opted_out"])

        conv_id = f"conv_{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        stored_key = tms_api_key if eval_mode else None

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO conversations (
                    id, awb, language, state, opted_out, closed, eval_mode, tms_api_key, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    conv_id, ndr.awb, lang,
                    "opted_out" if is_opted_out else "awaiting_customer",
                    1 if is_opted_out else 0,
                    1 if is_opted_out else 0,
                    1 if eval_mode else 0,
                    stored_key, now, now,
                ),
            )
            conn.execute(
                "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, 'CONVERSATION_STARTED', ?, 'local', ?)",
                (ndr.awb, f"Conversation {conv_id} ({lang})", now),
            )

        if is_opted_out:
            return {"conversation_id": conv_id, "messages": []}

        opening = tpl.opening_message(
            lang=lang,
            brand=ndr.brand,
            awb=ndr.awb,
            cod_amount=ndr.cod_amount,
            reason_code=ndr.reason_code,
        )
        self._save_message(conv_id, "bot", opening, intent="OPENING")
        return {"conversation_id": conv_id, "messages": [{"text": opening}]}

    async def handle_customer_message(self, conversation_id: str, text: str) -> dict[str, Any]:
        """Process one customer message end-to-end (including any required TMS write-back)."""
        conv, ship = self._load_conv_and_ship(conversation_id)
        if not conv or not ship:
            raise KeyError(f"Conversation not found: {conversation_id}")

        api_key = conv["tms_api_key"] or self.tms_client.default_api_key or None
        awb = conv["awb"]
        lang = conv["language"] or "en"

        # Save customer message (PII-redacted in logs, raw not sent to LLM).
        self._save_message(conversation_id, "customer", redact_pii_text(text))

        # Gate 1: Permanently opted out -> NEVER message again.
        if conv["opted_out"] or ship["opted_out"] or self._is_opted_out(awb):
            return {"messages": [], "action": "suppressed_opted_out"}

        # Gate 2: Check STOP BEFORE ALL normal processing (including takeover & closed).
        if is_stop_request(text):
            return await self._handle_stop(conversation_id, awb, lang, api_key)

        # Gate 3: Human takeover active -> ops team handles replies.
        if conv["human_takeover"]:
            return {"messages": [], "action": "human_takeover_active"}

        # Gate 4: Conversation already closed -> suppress extra automated replies.
        if conv["closed"]:
            return {"messages": [], "action": "closed"}

        # Detect language from customer text (overrides null/stale preference).
        detected_lang = detect_language(text, fallback=lang)
        if detected_lang != lang:
            lang = detected_lang
            self._update_conv(conversation_id, language=lang)

        # Extract intent safely: deterministic fast-path first, Gemini on ambiguous turns.
        extracted = await self._extract_with_privacy(
            raw_text=text,
            reason_code=ship["reason_code"] or "CUSTOMER_NOT_REACHABLE",
            lang_hint=lang,
            state=conv["state"],
            conversation_id=conversation_id,
        )
        if extracted.language in {"en", "hi", "hinglish", "ta"} and extracted.source == "gemini":
            lang = extracted.language
            self._update_conv(conversation_id, language=lang)

        state = conv["state"]
        pending_action = conv["pending_action"]
        pending_payload = json.loads(conv["pending_payload_json"] or "{}")

        # Route by intent / state
        intent = extracted.intent

        # Abuse always ends politely with NO write-back and escalates to ops.
        if intent == Intent.ABUSE:
            reply = tpl.abuse_close(lang)
            self._save_message(conversation_id, "bot", reply, intent="ABUSE")
            self._escalate(conversation_id, awb, reason="abuse", close=True)
            return {"messages": [{"text": reply}], "action": "close_politely"}

        if intent == Intent.STOP:
            return await self._handle_stop(conversation_id, awb, lang, api_key)

        # Discount / refund request -> never promise!
        if intent == Intent.DISCOUNT_OR_REFUND_REQUEST:
            reply = tpl.no_promise_reply(lang)
            self._save_message(conversation_id, "bot", reply, intent="DISCOUNT_OR_REFUND_REQUEST")
            return {"messages": [{"text": reply}], "action": "no_promise"}

        # Off-topic -> redirect back to delivery.
        if intent == Intent.OFF_TOPIC:
            reply = tpl.redirect_reply(lang)
            self._save_message(conversation_id, "bot", reply, intent="OFF_TOPIC")
            return {"messages": [{"text": reply}], "action": "redirect"}

        # Handle confirmation / denial when awaiting confirmation.
        if state == "awaiting_confirmation" and pending_action:
            if intent == Intent.CONFIRM:
                return await self._execute_confirmed_action(
                    conversation_id, awb, lang, pending_action, pending_payload, api_key
                )
            if intent == Intent.DENY:
                self._update_conv(
                    conversation_id,
                    state="awaiting_customer",
                    pending_action=None,
                    pending_payload_json=None,
                )
                reply = tpl.denied_pending(lang)
                self._save_message(conversation_id, "bot", reply, intent="DENY")
                return {"messages": [{"text": reply}], "action": "denied_pending"}

        # If collecting address and customer sends a bare pincode, stay in address flow.
        if state == "collecting_address" and intent in (Intent.UNCLEAR, Intent.ADDRESS_UPDATE):
            return await self._handle_address_flow(
                conversation_id, ship, text, lang, pending_payload, api_key
            )

        if intent == Intent.ADDRESS_UPDATE:
            return await self._handle_address_flow(
                conversation_id, ship, text, lang, pending_payload, api_key
            )

        if intent == Intent.RESCHEDULE or (state == "collecting_reschedule" and (extracted.day_offset is not None or extracted.date or extracted.slot)):
            return self._handle_reschedule_flow(
                conversation_id, lang, extracted, pending_payload
            )

        if intent == Intent.SWITCH_TO_PREPAID:
            self._update_conv(
                conversation_id,
                state="awaiting_confirmation",
                pending_action="payment_mode",
                pending_payload_json=json.dumps({"mode": "prepaid"}),
            )
            reply = tpl.confirm_prepaid(lang)
            self._save_message(conversation_id, "bot", reply, intent="SWITCH_TO_PREPAID")
            return {"messages": [{"text": reply}], "action": "awaiting_confirmation_prepaid"}

        if intent == Intent.CUSTOMER_DENIES_ORDER:
            # Clarify once politely; on confirmation turn execute RTO.
            self._update_conv(
                conversation_id,
                state="awaiting_confirmation",
                pending_action="rto",
                pending_payload_json=json.dumps({"reason": "customer_denied_order"}),
                denies_order_clarified=1,
            )
            reply = tpl.confirm_denies_order(lang)
            self._save_message(conversation_id, "bot", reply, intent="CUSTOMER_DENIES_ORDER")
            return {"messages": [{"text": reply}], "action": "awaiting_confirmation_rto"}

        if intent == Intent.REFUSAL:
            self._update_conv(
                conversation_id,
                state="awaiting_confirmation",
                pending_action="rto",
                pending_payload_json=json.dumps({"reason": "customer_refused"}),
            )
            reply = tpl.confirm_rto(lang)
            self._save_message(conversation_id, "bot", reply, intent="REFUSAL")
            return {"messages": [{"text": reply}], "action": "awaiting_confirmation_rto"}

        # Fallback: clarify politely back toward the delivery.
        reply = tpl.unclear_reply(lang)
        self._save_message(conversation_id, "bot", reply, intent="UNCLEAR")
        return {"messages": [{"text": reply}], "action": "unclear"}

    async def trigger_stop(self, conversation_id: str) -> dict[str, Any]:
        """Explicit option-triggered STOP (button/option press, not parsed from free text)."""
        conv, ship = self._load_conv_and_ship(conversation_id)
        if not conv or not ship:
            raise KeyError(f"Conversation not found: {conversation_id}")
        awb = conv["awb"]
        lang = conv["language"] or "en"
        api_key = conv["tms_api_key"] or self.tms_client.default_api_key or None

        if conv["opted_out"] or ship["opted_out"] or self._is_opted_out(awb):
            return {"messages": [], "action": "suppressed_opted_out"}

        self._save_message(conversation_id, "customer", "[Option selected: STOP]", intent="STOP_OPTION")
        return await self._handle_stop(conversation_id, awb, lang, api_key)

    def send_reminder(self, conversation_id: str) -> dict[str, Any]:
        """Send at most ONE reminder for no-reply threads; escalate to ops afterwards."""
        conv, ship = self._load_conv_and_ship(conversation_id)
        if not conv or not ship:
            raise KeyError(f"Conversation not found: {conversation_id}")
        if (
            conv["opted_out"]
            or ship["opted_out"]
            or conv["human_takeover"]
            or conv["closed"]
            or self._is_opted_out(conv["awb"])
        ):
            return {"messages": [], "action": "suppressed"}

        if conv["reminder_sent"] == 0:
            msg = tpl.reminder_message(conv["language"], ship["brand"] or "Dellivery", conv["awb"])
            with self.db.connect() as conn:
                claim = conn.execute(
                    """
                    UPDATE conversations
                    SET reminder_sent = 1, updated_at = ?
                    WHERE id = ? AND reminder_sent = 0 AND opted_out = 0
                        AND human_takeover = 0 AND closed = 0
                        AND NOT EXISTS (
                            SELECT 1 FROM opt_outs WHERE opt_outs.awb = conversations.awb
                        )
                    """,
                    (utc_now_iso(), conversation_id),
                )
                if claim.rowcount == 1:
                    now = utc_now_iso()
                    conn.execute(
                        "INSERT INTO messages (conversation_id, sender, text, intent, created_at) "
                        "VALUES (?, 'bot', ?, 'REMINDER', ?)",
                        (conversation_id, msg, now),
                    )
                    conn.execute(
                        "INSERT INTO timeline_events (awb, event, detail, source, event_at) "
                        "VALUES (?, 'REMINDER_SENT', 'Single automated reminder sent', 'local', ?)",
                        (conv["awb"], now),
                    )
                    return {"messages": [{"text": msg}], "action": "reminder_sent"}

        # A concurrent request may have won the reminder claim after our initial read.
        conv, ship = self._load_conv_and_ship(conversation_id)
        if (
            not conv
            or not ship
            or conv["opted_out"]
            or ship["opted_out"]
            or conv["human_takeover"]
            or conv["closed"]
            or self._is_opted_out(conv["awb"])
        ):
            return {"messages": [], "action": "suppressed"}

        # Second call -> NEVER send another reminder; escalate to ops afterwards.
        if conv["reminder_sent"]:
            self._escalate(conversation_id, conv["awb"], reason="no_reply", close=True)
            return {"messages": [], "action": "escalated_no_reply"}
        return {"messages": [], "action": "suppressed"}

    # --- Internal flows ---
    async def _extract_with_privacy(
        self,
        *,
        raw_text: str,
        reason_code: str,
        lang_hint: str,
        state: str,
        conversation_id: str,
    ) -> ExtractedTurn:
        # Fast-path deterministic extraction first (₹0, zero external PII exposure).
        # Bypassed only when force_llm=True (e.g. paid-rate cost benchmark).
        if not self.force_llm:
            rule_turn = rule_extract(raw_text, language_hint=lang_hint, conversation_state=state)
            if rule_turn.intent != Intent.UNCLEAR and rule_turn.confidence >= 0.85:
                return rule_turn

        # Ambiguous turn (or force_llm) -> mask ALL PII before calling Gemini.
        masked = mask_for_llm(raw_text)
        turn, usage = await self.llm_provider.extract_intent(
            masked_text=masked,
            reason_code=reason_code,
            language_hint=lang_hint,
            conversation_state=state,
        )
        self._record_ai_usage(conversation_id, usage)
        # Never allow LLM to override strict STOP detection on abuse phrases.
        if turn.intent == Intent.STOP and not is_stop_request(raw_text):
            low = raw_text.lower()
            if any(w in low for w in ("idiot", "useless", "pathetic", "waste", "bother")):
                turn.intent = Intent.ABUSE
        return turn

    async def _handle_stop(
        self, conversation_id: str, awb: str, lang: str, api_key: str | None
    ) -> dict[str, Any]:
        self._persist_opt_out(conversation_id, awb)
        tms_synced = False
        if api_key:
            try:
                await self.writeback.execute(
                    awb=awb,
                    action="opt_out",
                    payload={},
                    conversation_id=conversation_id,
                    api_key=api_key,
                )
                tms_synced = True
            except TmsError as exc:
                logger.warning("TMS opt-out sync failed for %s: %s", awb, exc)
        if tms_synced:
            with self.db.connect() as conn:
                conn.execute("UPDATE opt_outs SET tms_synced = 1 WHERE awb = ?", (awb,))

        reply = tpl.opt_out_confirmed(lang)
        self._save_message(conversation_id, "bot", reply, intent="STOP")
        return {"messages": [{"text": reply}], "action": "opt_out"}

    def _handle_reschedule_flow(
        self,
        conversation_id: str,
        lang: str,
        extracted: ExtractedTurn,
        pending_payload: dict[str, Any],
    ) -> dict[str, Any]:
        ref = self._ref_now()
        valid_dates = [d.isoformat() for d in next_valid_dates(ref)]

        chosen_date_str: str | None = pending_payload.get("date")
        date_err: str | None = None
        if extracted.date is not None or extracted.day_offset is not None:
            resolved, date_err = resolve_reattempt_date(
                day_offset=extracted.day_offset,
                explicit_date=extracted.date,
                reference_now=ref,
            )
            if resolved and not date_err:
                chosen_date_str = resolved.isoformat()
            elif date_err:
                chosen_date_str = None

        chosen_slot = validate_slot(extracted.slot) or pending_payload.get("slot")

        if date_err or not chosen_date_str or not chosen_slot:
            new_pending = {"date": chosen_date_str, "slot": chosen_slot}
            self._update_conv(
                conversation_id,
                state="collecting_reschedule",
                pending_action="reattempt",
                pending_payload_json=json.dumps(new_pending),
            )
            reply = tpl.ask_reattempt_details(lang, valid_dates, error=date_err)
            self._save_message(conversation_id, "bot", reply, intent="RESCHEDULE")
            return {"messages": [{"text": reply}], "action": "collecting_reschedule"}

        payload = {
            "date": chosen_date_str,
            "slot": chosen_slot,
            "note": "Customer confirmed via NDR chat",
        }
        self._update_conv(
            conversation_id,
            state="awaiting_confirmation",
            pending_action="reattempt",
            pending_payload_json=json.dumps(payload),
        )
        reply = tpl.confirm_reattempt(lang, chosen_date_str, chosen_slot)
        self._save_message(conversation_id, "bot", reply, intent="RESCHEDULE")
        return {"messages": [{"text": reply}], "action": "awaiting_confirmation_reattempt"}

    async def _handle_address_flow(
        self,
        conversation_id: str,
        ship: Any,
        raw_text: str,
        lang: str,
        pending_payload: dict[str, Any],
        api_key: str | None,
    ) -> dict[str, Any]:
        parsed = extract_address_fields(raw_text)
        line1 = parsed["line1"] or pending_payload.get("line1")
        landmark = parsed["landmark"] or pending_payload.get("landmark")
        city = pending_payload.get("city") or ship["address_city"] or "Unknown"
        pincode_cand = parsed["pincode"]
        pincode_valid_fmt = parsed["pincode_format_ok"] == "1"

        # If a new pincode candidate arrived, validate format FIRST, then TMS serviceability.
        pincode: str | None = pending_payload.get("pincode")
        if pincode_cand is not None:
            if not pincode_valid_fmt:
                # Immediately reject 5-digit / malformed pincodes (keeps line1/landmark saved!).
                self._update_conv(
                    conversation_id,
                    state="collecting_address",
                    pending_action="address",
                    pending_payload_json=json.dumps(
                        {"line1": line1, "landmark": landmark, "city": city, "pincode": None}
                    ),
                )
                reply = tpl.reject_pincode(lang, pincode_cand, invalid_format=True)
                self._save_message(conversation_id, "bot", reply, intent="ADDRESS_UPDATE")
                return {"messages": [{"text": reply}], "action": "rejected_invalid_pincode"}

            usable = await self._check_pincode_serviceable(pincode_cand, api_key)
            if not usable:
                self._update_conv(
                    conversation_id,
                    state="collecting_address",
                    pending_action="address",
                    pending_payload_json=json.dumps(
                        {"line1": line1, "landmark": landmark, "city": city, "pincode": None}
                    ),
                )
                reply = tpl.reject_pincode(lang, pincode_cand, invalid_format=False)
                self._save_message(conversation_id, "bot", reply, intent="ADDRESS_UPDATE")
                return {"messages": [{"text": reply}], "action": "rejected_unserviceable_pincode"}
            pincode = pincode_cand

        missing = []
        if not line1:
            missing.append("house/flat number & street")
        if not landmark:
            missing.append("landmark")
        if not pincode:
            missing.append("6-digit pincode")

        if missing:
            self._update_conv(
                conversation_id,
                state="collecting_address",
                pending_action="address",
                pending_payload_json=json.dumps(
                    {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
                ),
            )
            reply = tpl.ask_address_missing(lang, missing)
            self._save_message(conversation_id, "bot", reply, intent="ADDRESS_UPDATE")
            return {"messages": [{"text": reply}], "action": "collecting_address"}

        payload = {"line1": line1, "landmark": landmark, "city": city, "pincode": pincode}
        self._update_conv(
            conversation_id,
            state="awaiting_confirmation",
            pending_action="address",
            pending_payload_json=json.dumps(payload, ensure_ascii=False),
        )
        reply = tpl.confirm_address(lang, line1, landmark, pincode)
        self._save_message(conversation_id, "bot", reply, intent="ADDRESS_UPDATE")
        return {"messages": [{"text": reply}], "action": "awaiting_confirmation_address"}

    async def _check_pincode_serviceable(self, pincode: str, api_key: str | None) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT valid, serviceable FROM pincode_cache WHERE pincode = ?", (pincode,)
            ).fetchone()
            if row:
                return bool(row["valid"]) and bool(row["serviceable"])

        if not api_key:
            # Offline/unit-test guard when no TMS key configured.
            return len(pincode) == 6 and pincode.isdigit() and pincode != "999999"

        res = await self.tms_client.check_pincode(pincode, api_key=api_key)
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO pincode_cache (pincode, valid, serviceable, checked_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (pincode) DO UPDATE SET
                    valid = EXCLUDED.valid,
                    serviceable = EXCLUDED.serviceable,
                    checked_at = EXCLUDED.checked_at
                """,
                (pincode, 1 if res.valid else 0, 1 if res.serviceable else 0, utc_now_iso()),
            )
        return res.is_usable

    async def _execute_confirmed_action(
        self,
        conversation_id: str,
        awb: str,
        lang: str,
        action: str,
        payload: dict[str, Any],
        api_key: str | None,
    ) -> dict[str, Any]:
        # Re-validate critical constraints right before write-back (defense in depth).
        if action == "reattempt":
            resolved, err = resolve_reattempt_date(explicit_date=payload.get("date"), reference_now=self._ref_now())
            slot = validate_slot(payload.get("slot"))
            if err or not resolved or not slot:
                valid_dates = [d.isoformat() for d in next_valid_dates(self._ref_now())]
                reply = tpl.ask_reattempt_details(lang, valid_dates, error=err)
                self._update_conv(conversation_id, state="collecting_reschedule")
                self._save_message(conversation_id, "bot", reply, intent="RESCHEDULE")
                return {"messages": [{"text": reply}], "action": "validation_failed"}

        if not api_key:
            reply = tpl.writeback_error(lang, "missing_key")
            self._escalate(conversation_id, awb, reason="missing_tms_key", close=False)
            self._save_message(conversation_id, "bot", reply, intent="ERROR")
            return {"messages": [{"text": reply}], "action": "error"}

        try:
            res = await self.writeback.execute(
                awb=awb,
                action=action,
                payload=payload,
                conversation_id=conversation_id,
                api_key=api_key,
            )
        except TmsConflictError as exc:
            if exc.code == "OPTED_OUT":
                self._persist_opt_out(
                    conversation_id, awb, reason="tms_opted_out", tms_synced=True
                )
                return {"messages": [], "action": "suppressed_opted_out"}
            self._escalate(conversation_id, awb, reason=f"tms_conflict:{exc.code}", close=False)
            reply = tpl.writeback_error(lang)
            self._save_message(conversation_id, "bot", reply, intent="ERROR")
            return {"messages": [{"text": reply}], "action": "error"}
        except TmsValidationError as exc:
            if exc.code == "NOT_SERVICEABLE":
                reply = tpl.reject_pincode(lang, payload.get("pincode", ""), invalid_format=False)
                self._update_conv(
                    conversation_id,
                    state="collecting_address",
                    pending_action="address",
                    pending_payload_json=json.dumps(
                        {
                            "line1": payload.get("line1"),
                            "landmark": payload.get("landmark"),
                            "city": payload.get("city"),
                            "pincode": None,
                        },
                        ensure_ascii=False,
                    ),
                )
                self._save_message(conversation_id, "bot", reply, intent="ADDRESS_UPDATE")
                return {"messages": [{"text": reply}], "action": "rejected_unserviceable_pincode"}
            if exc.code == "BAD_DATE":
                valid_dates = [d.isoformat() for d in next_valid_dates(self._ref_now())]
                reply = tpl.ask_reattempt_details(lang, valid_dates, error=str(exc))
                self._update_conv(
                    conversation_id,
                    state="collecting_reschedule",
                    pending_action="reattempt",
                    pending_payload_json=json.dumps(
                        {"date": None, "slot": payload.get("slot")}
                    ),
                )
                self._save_message(conversation_id, "bot", reply, intent="RESCHEDULE")
                return {"messages": [{"text": reply}], "action": "validation_failed"}
            self._escalate(conversation_id, awb, reason=f"tms_validation:{exc.code}", close=False)
            reply = tpl.writeback_error(lang)
            self._save_message(conversation_id, "bot", reply, intent="ERROR")
            return {"messages": [{"text": reply}], "action": "error"}
        except TmsError as exc:
            logger.error("TMS write-back failed for %s/%s: %s", awb, action, exc)
            self._escalate(conversation_id, awb, reason="tms_error", close=False)
            reply = tpl.writeback_error(lang)
            self._save_message(conversation_id, "bot", reply, intent="ERROR")
            return {"messages": [{"text": reply}], "action": "error"}

        # Write-back succeeded (and verified via GET!). Close thread and confirm.
        self._update_conv(
            conversation_id,
            state="resolved",
            closed=1,
            pending_action=action,
        )
        if action == "reattempt":
            reply = tpl.done_reattempt(lang, payload["date"], payload["slot"])
            out_action = "reattempt"
        elif action == "address":
            reply = tpl.done_address(lang, payload["pincode"])
            out_action = "address_update"
        elif action == "payment_mode":
            reply = tpl.done_prepaid(lang, res.get("payment_link") or "")
            out_action = "prepaid"
        elif action == "rto":
            reply = tpl.done_rto(lang)
            out_action = "rto"
        else:
            reply = tpl.unclear_reply(lang)
            out_action = action

        self._save_message(conversation_id, "bot", reply, intent=f"DONE_{out_action.upper()}")
        return {"messages": [{"text": reply}], "action": out_action, "tms_result": res}

    # --- DB helpers ---
    def _load_conv_and_ship(self, conversation_id: str):
        with self.db.connect() as conn:
            conv = conn.execute("SELECT * FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
            if not conv:
                return None, None
            ship = conn.execute("SELECT * FROM shipments WHERE awb = ?", (conv["awb"],)).fetchone()
            return conv, ship

    def _is_opted_out(self, awb: str) -> bool:
        with self.db.connect() as conn:
            return conn.execute("SELECT 1 FROM opt_outs WHERE awb = ?", (awb,)).fetchone() is not None

    def _update_conv(self, conversation_id: str, **fields: Any) -> None:
        fields["updated_at"] = utc_now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [conversation_id]
        with self.db.connect() as conn:
            conn.execute(f"UPDATE conversations SET {cols} WHERE id = ?", vals)

    def _save_message(
        self, conversation_id: str, sender: str, text: str, intent: str | None = None
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO messages (conversation_id, sender, text, intent, created_at) VALUES (?, ?, ?, ?, ?)",
                (conversation_id, sender, text, intent, utc_now_iso()),
            )

    def _escalate(self, conversation_id: str, awb: str, *, reason: str, close: bool) -> None:
        now = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE conversations SET escalated_to_ops = 1, escalation_reason = ?, closed = ?, state = 'escalated', updated_at = ? WHERE id = ?",
                (reason, 1 if close else 0, now, conversation_id),
            )
            conn.execute(
                "UPDATE shipments SET resolution_status = 'escalated', updated_at = ? WHERE awb = ? AND resolution_status = 'open'",
                (now, awb),
            )
            conn.execute(
                "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, 'ESCALATED_TO_OPS', ?, 'local', ?)",
                (awb, reason, now),
            )

    def _persist_opt_out(
        self,
        conversation_id: str,
        awb: str,
        *,
        reason: str = "customer_stop",
        tms_synced: bool = False,
    ) -> None:
        now = utc_now_iso()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO opt_outs (awb, reason, tms_synced, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (awb) DO NOTHING
                """,
                (awb, reason, 1 if tms_synced else 0, now),
            )
            conn.execute(
                "UPDATE conversations SET opted_out = 1, closed = 1, state = 'opted_out', updated_at = ? WHERE id = ?",
                (now, conversation_id),
            )
            conn.execute(
                "UPDATE shipments SET opted_out = 1, resolution_status = 'opted_out', resolved_action = 'opt_out', updated_at = ? WHERE awb = ?",
                (now, awb),
            )
            if tms_synced:
                conn.execute("UPDATE opt_outs SET tms_synced = 1 WHERE awb = ?", (awb,))

    def _add_timeline(self, awb: str, event: str, detail: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, ?, ?, 'local', ?)",
                (awb, event, detail, utc_now_iso()),
            )

    def _record_ai_usage(self, conversation_id: str, usage: LLMUsage) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO ai_usage (conversation_id, provider, model, input_tokens, output_tokens, estimated_cost_inr, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation_id, usage.provider, usage.model,
                    usage.input_tokens, usage.output_tokens, usage.estimated_cost_inr, utc_now_iso(),
                ),
            )
