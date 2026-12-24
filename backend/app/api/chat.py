"""Customer web-chat API routes (replaces paid Twilio/WhatsApp integrations)."""

from typing import Literal
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, model_validator

from app.tms.client import TmsError
from app.tms.schemas import TmsAddress, TmsCustomer, TmsNdrEvent
from app.db import utc_now_iso

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatStartRequest(BaseModel):
    awb: str | None = None
    reason_code: str = "CUSTOMER_NOT_REACHABLE"
    language: str = "en"
    brand: str = "Wakefit"
    customer_name: str = "Demo Customer"
    cod_amount: float = 599
    create_sandbox_ndr: bool = False


class ChatMessageRequest(BaseModel):
    text: str | None = None
    option: Literal["stop"] | None = None

    @model_validator(mode="after")
    def _validate_payload(self):
        if self.option != "stop" and (not self.text or not self.text.strip()):
            raise ValueError("Provide either non-empty 'text' or option='stop'")
        return self


@router.post("/start")
async def start_chat(payload: ChatStartRequest, request: Request):
    db = request.app.state.db
    tms = request.app.state.tms_client
    orch = request.app.state.orchestrator
    settings = request.app.state.settings

    ndr: TmsNdrEvent | None = None

    if payload.awb:
        # Try local DB first so customers can open existing synced NDRs without extra TMS calls.
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM shipments WHERE awb = ?", (payload.awb,)).fetchone()
        if row:
            # Reuse latest open conversation if present
            with db.connect() as conn:
                conv = conn.execute(
                    "SELECT id FROM conversations WHERE awb = ? ORDER BY created_at DESC LIMIT 1",
                    (payload.awb,),
                ).fetchone()
            if conv:
                return _serialize_conversation(db, conv["id"])
            ndr = TmsNdrEvent(
                ndr_id=row["ndr_id"] or f"NDR_{row['awb']}",
                awb=row["awb"],
                brand=row["brand"] or "Dellivery",
                reason_code=row["reason_code"] or "CUSTOMER_NOT_REACHABLE",
                courier_remark=row["courier_remark"],
                attempt_no=row["attempt_no"] or 1,
                attempted_at=row["attempted_at"] or utc_now_iso(),
                payment_mode=row["payment_mode"] or "COD",
                cod_amount=row["cod_amount"] or 0,
                customer=TmsCustomer(
                    name=row["customer_name"] or "Customer",
                    phone="0000000000",
                    preferred_language=row["preferred_language"] or "en",
                ),
                address=TmsAddress(
                    line1=row["address_line1"] or "",
                    landmark=row["address_landmark"],
                    city=row["address_city"] or "Mumbai",
                    pincode=row["address_pincode"] or "400013",
                ),
            )
        elif settings.tms_api_key:
            try:
                ndr = await tms.get_ndr_by_awb(payload.awb)
            except TmsError as exc:
                raise HTTPException(status_code=502, detail=f"TMS lookup failed: {exc}") from exc
        if ndr is None:
            raise HTTPException(status_code=404, detail=f"Shipment {payload.awb} not found")
    elif payload.create_sandbox_ndr and settings.tms_api_key:
        import uuid
        ndr = await tms.create_sandbox_ndr(
            reason_code=payload.reason_code,
            language=payload.language,
            customer_name=payload.customer_name,
            idempotency_key=f"demo-{uuid.uuid4().hex[:16]}",
        )
    else:
        import uuid
        ndr = TmsNdrEvent(
            ndr_id=f"NDRDEMO{uuid.uuid4().hex[:6].upper()}",
            awb=f"DLVDEMO{uuid.uuid4().hex[:6].upper()}",
            brand=payload.brand,
            reason_code=payload.reason_code,
            courier_remark="Demo failed delivery",
            attempt_no=1,
            attempted_at=utc_now_iso(),
            payment_mode="COD",
            cod_amount=payload.cod_amount,
            customer=TmsCustomer(
                name=payload.customer_name,
                phone="9000000000",
                preferred_language=payload.language,
            ),
            address=TmsAddress(line1="108, Civil Lines", city="Mumbai", pincode="400013"),
        )

    started = orch.start_conversation(
        ndr,
        eval_mode=False,
        language_override=payload.language if not payload.awb else None,
    )
    return _serialize_conversation(db, started["conversation_id"])


@router.get("/{conversation_id}")
async def get_chat(conversation_id: str, request: Request):
    db = request.app.state.db
    data = _serialize_conversation(db, conversation_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return data


@router.post("/{conversation_id}/messages")
async def post_chat_message(conversation_id: str, payload: ChatMessageRequest, request: Request):
    orch = request.app.state.orchestrator
    db = request.app.state.db
    try:
        if payload.option == "stop":
            result = await orch.trigger_stop(conversation_id)
        else:
            result = await orch.handle_customer_message(conversation_id, payload.text or "")
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc
    data = _serialize_conversation(db, conversation_id)
    data["last_action"] = result.get("action")
    return data


@router.post("/{conversation_id}/stop")
async def stop_chat_option(conversation_id: str, request: Request):
    """Explicit STOP option trigger (button press) — opts out in TMS and suppresses future messages."""
    orch = request.app.state.orchestrator
    db = request.app.state.db
    try:
        result = await orch.trigger_stop(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc
    data = _serialize_conversation(db, conversation_id)
    data["last_action"] = result.get("action")
    return data


@router.post("/{conversation_id}/reminder")
async def trigger_reminder(conversation_id: str, request: Request):
    orch = request.app.state.orchestrator
    db = request.app.state.db
    try:
        result = orch.send_reminder(conversation_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc
    data = _serialize_conversation(db, conversation_id)
    data["last_action"] = result.get("action")
    return data


def _serialize_conversation(db, conversation_id: str):
    with db.connect() as conn:
        conv = conn.execute(
            "SELECT id, awb, language, state, pending_action, reminder_sent, escalated_to_ops, "
            "escalation_reason, human_takeover, opted_out, closed, created_at, updated_at "
            "FROM conversations WHERE id = ?",
            (conversation_id,),
        ).fetchone()
        if not conv:
            return None
        ship = conn.execute(
            "SELECT awb, brand, reason_code, cod_amount, payment_mode, payment_link, "
            "tms_status, next_attempt_date, next_attempt_slot, address_line1, address_landmark, "
            "address_city, address_pincode, opted_out, resolution_status, resolved_action "
            "FROM shipments WHERE awb = ?",
            (conv["awb"],),
        ).fetchone()
        msgs = conn.execute(
            "SELECT id, sender, text, intent, created_at FROM messages WHERE conversation_id = ? ORDER BY id ASC",
            (conversation_id,),
        ).fetchall()
    return {
        "conversation_id": conv["id"],
        "awb": conv["awb"],
        "language": conv["language"],
        "state": conv["state"],
        "pending_action": conv["pending_action"],
        "reminder_sent": bool(conv["reminder_sent"]),
        "escalated_to_ops": bool(conv["escalated_to_ops"]),
        "escalation_reason": conv["escalation_reason"],
        "human_takeover": bool(conv["human_takeover"]),
        "opted_out": bool(conv["opted_out"]),
        "closed": bool(conv["closed"]),
        "shipment": dict(ship) if ship else None,
        "messages": [dict(m) for m in msgs],
    }
