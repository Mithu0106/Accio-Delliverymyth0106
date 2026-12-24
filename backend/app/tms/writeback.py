"""Safe, idempotent TMS write-back coordinator backed by a SQLite outbox.

Prevents double-booking and lost-response bugs by:
1. Generating a deterministic Idempotency-Key from (awb, action, canonical payload).
2. Recording the intent in `pending_writes` BEFORE calling the TMS.
3. Skipping duplicate writes if already marked succeeded/verified.
4. On ambiguous transport/5xx failure, calling GET /v1/shipments/{awb} to check
   whether the write actually landed before retrying with the SAME key.
5. Verifying final TMS state before returning success to the conversation agent.
"""

import hashlib
import json
import logging
from typing import Any

from app.db import Database, utc_now_iso
from app.tms.client import (
    TmsClient,
    TmsConflictError,
    TmsError,
    TmsTransportUncertainError,
    TmsValidationError,
)
from app.tms.schemas import TmsShipment, TmsWriteResponse

logger = logging.getLogger(__name__)


def make_idempotency_key(awb: str, action: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(f"{awb}:{action}:{canonical}".encode("utf-8")).hexdigest()[:24]
    return f"dlv-{awb}-{action}-{digest}"


def _matches_expected_state(shipment: TmsShipment, action: str, payload: dict[str, Any]) -> bool:
    """Return True if the live TMS shipment reflects the completed write action."""
    if action == "reattempt":
        return (
            shipment.status == "REATTEMPT_SCHEDULED"
            and shipment.next_attempt is not None
            and shipment.next_attempt.date == payload["date"]
            and shipment.next_attempt.slot == payload["slot"]
        )
    if action == "address":
        return (
            shipment.address.pincode == payload["pincode"]
            and shipment.address.line1.strip().lower() == payload["line1"].strip().lower()
        )
    if action == "payment_mode":
        return shipment.payment_mode in {"PREPAID_PENDING", "PREPAID"} and bool(shipment.payment_link)
    if action == "rto":
        return shipment.status == "RTO_CONFIRMED"
    if action == "opt_out":
        return shipment.opted_out is True
    return False


class WritebackService:
    """Executes and recovers TMS write operations with outbox persistence."""

    def __init__(self, db: Database, client: TmsClient):
        self.db = db
        self.client = client

    async def execute(
        self,
        *,
        awb: str,
        action: str,
        payload: dict[str, Any],
        conversation_id: str | None = None,
        api_key: str | None = None,
        verify: bool = True,
    ) -> dict[str, Any]:
        idem_key = make_idempotency_key(awb, action, payload)
        now = utc_now_iso()

        # 1. Check outbox for existing completed/in-flight record.
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_writes WHERE idempotency_key = ?", (idem_key,)
            ).fetchone()
            if row and row["status"] in ("succeeded", "verified"):
                cached = json.loads(row["response_json"] or "{}")
                logger.info("Outbox dedupe hit for %s (%s)", awb, action)
                return cached
            if not row:
                conn.execute(
                    """
                    INSERT INTO pending_writes
                    (idempotency_key, awb, conversation_id, action, payload_json, status, attempts, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                    """,
                    (idem_key, awb, conversation_id, action, json.dumps(payload, ensure_ascii=False), now, now),
                )

        # 2. Execute write with deterministic Idempotency-Key.
        write_resp: TmsWriteResponse | None = None
        recovered_shipment: TmsShipment | None = None

        for attempt in range(2):
            self._increment_attempt(idem_key)
            try:
                write_resp = await self._dispatch(awb, action, payload, idem_key, api_key)
                break
            except TmsTransportUncertainError as exc:
                logger.warning("Uncertain write outcome for %s/%s: %s — verifying via GET", awb, action, exc)
                # 3. Inspect live TMS state before retrying!
                try:
                    ship = await self.client.get_shipment(awb, api_key=api_key)
                    if _matches_expected_state(ship, action, payload):
                        recovered_shipment = ship
                        logger.info("Recovered lost response for %s/%s via GET verification", awb, action)
                        break
                except TmsError as verify_exc:
                    logger.warning("Verification GET failed for %s: %s", awb, verify_exc)
                if attempt == 0:
                    # Safe to retry once with the SAME Idempotency-Key.
                    continue
                self._mark_failed(idem_key, str(exc))
                raise
            except (TmsConflictError, TmsValidationError, TmsError) as exc:
                self._mark_failed(idem_key, str(exc))
                raise

        # 4. Verify final TMS state before confirming to customer.
        final_shipment: TmsShipment | None = recovered_shipment
        if final_shipment is None and verify:
            try:
                ship = await self.client.get_shipment(awb, api_key=api_key)
                if _matches_expected_state(ship, action, payload):
                    final_shipment = ship
                else:
                    logger.warning("Post-write verification mismatch for %s/%s", awb, action)
            except TmsError as exc:
                logger.warning("Post-write GET verification failed for %s: %s", awb, exc)

        result = self._build_result(write_resp, final_shipment, idem_key)
        status = "verified" if final_shipment is not None else "succeeded"

        with self.db.connect() as conn:
            conn.execute(
                """
                UPDATE pending_writes
                SET status = ?, response_json = ?, last_error = NULL, updated_at = ?
                WHERE idempotency_key = ?
                """,
                (status, json.dumps(result, ensure_ascii=False), utc_now_iso(), idem_key),
            )
            self._sync_local_shipment(conn, awb, action, result)

        return result

    async def _dispatch(
        self,
        awb: str,
        action: str,
        payload: dict[str, Any],
        idem_key: str,
        api_key: str | None,
    ) -> TmsWriteResponse:
        if action == "reattempt":
            return await self.client.schedule_reattempt(
                awb,
                date=payload["date"],
                slot=payload["slot"],
                note=payload.get("note", "Customer confirmed via NDR chat"),
                idempotency_key=idem_key,
                api_key=api_key,
            )
        if action == "address":
            return await self.client.update_address(
                awb,
                line1=payload["line1"],
                landmark=payload.get("landmark", ""),
                city=payload["city"],
                pincode=payload["pincode"],
                idempotency_key=idem_key,
                api_key=api_key,
            )
        if action == "payment_mode":
            return await self.client.switch_to_prepaid(
                awb, idempotency_key=idem_key, api_key=api_key
            )
        if action == "rto":
            return await self.client.mark_rto(
                awb,
                reason=payload.get("reason", "customer_refused"),
                idempotency_key=idem_key,
                api_key=api_key,
            )
        if action == "opt_out":
            return await self.client.opt_out(awb, idempotency_key=idem_key, api_key=api_key)
        raise ValueError(f"Unsupported write-back action: {action}")

    def _increment_attempt(self, idem_key: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE pending_writes SET attempts = attempts + 1, updated_at = ? WHERE idempotency_key = ?",
                (utc_now_iso(), idem_key),
            )

    def _mark_failed(self, idem_key: str, error: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE pending_writes SET status = 'failed', last_error = ?, updated_at = ? WHERE idempotency_key = ?",
                (error[:500], utc_now_iso(), idem_key),
            )

    def _build_result(
        self,
        write_resp: TmsWriteResponse | None,
        shipment: TmsShipment | None,
        idem_key: str,
    ) -> dict[str, Any]:
        src = shipment if shipment is not None else write_resp
        assert src is not None
        return {
            "awb": src.awb,
            "status": src.status,
            "payment_mode": src.payment_mode,
            "payment_link": src.payment_link,
            "opted_out": src.opted_out,
            "next_attempt": src.next_attempt.model_dump() if src.next_attempt else None,
            "address": src.address.model_dump(),
            "verified": shipment is not None,
            "idempotency_key": idem_key,
        }

    def _sync_local_shipment(self, conn, awb: str, action: str, result: dict[str, Any]) -> None:
        now = utc_now_iso()
        na = result.get("next_attempt") or {}
        addr = result.get("address") or {}
        resolution_map = {
            "reattempt": ("resolved", "reattempt"),
            "address": ("resolved", "address_update"),
            "payment_mode": ("resolved", "prepaid"),
            "rto": ("rto", "rto"),
            "opt_out": ("opted_out", "opt_out"),
        }
        res_status, res_action = resolution_map.get(action, ("open", action))

        existing = conn.execute("SELECT awb FROM shipments WHERE awb = ?", (awb,)).fetchone()
        if existing:
            conn.execute(
                """
                UPDATE shipments
                SET tms_status = ?,
                    payment_mode = ?,
                    payment_link = COALESCE(?, payment_link),
                    opted_out = ?,
                    next_attempt_date = COALESCE(?, next_attempt_date),
                    next_attempt_slot = COALESCE(?, next_attempt_slot),
                    address_line1 = COALESCE(?, address_line1),
                    address_landmark = COALESCE(?, address_landmark),
                    address_city = COALESCE(?, address_city),
                    address_pincode = COALESCE(?, address_pincode),
                    resolution_status = ?,
                    resolved_action = ?,
                    resolved_at = ?,
                    updated_at = ?
                WHERE awb = ?
                """,
                (
                    result["status"],
                    result["payment_mode"],
                    result.get("payment_link"),
                    1 if result.get("opted_out") else 0,
                    na.get("date"),
                    na.get("slot"),
                    addr.get("line1"),
                    addr.get("landmark"),
                    addr.get("city"),
                    addr.get("pincode"),
                    res_status,
                    res_action,
                    now,
                    now,
                    awb,
                ),
            )
        detail = json.dumps(
            {
                "status": result["status"],
                "verified": result["verified"],
                "next_attempt": result.get("next_attempt"),
                "pincode": addr.get("pincode"),
                "payment_mode": result.get("payment_mode"),
            },
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, ?, ?, 'tms', ?)",
            (awb, f"WRITEBACK_{action.upper()}", detail, now),
        )
