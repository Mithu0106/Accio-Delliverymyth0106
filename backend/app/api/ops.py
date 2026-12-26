"""Operations dashboard routes: shipments, filters, timelines, takeover, metrics, NDR sync."""

from datetime import datetime
from statistics import median

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.db import utc_now_iso
from app.tms.client import TmsError

router = APIRouter(prefix="/api/ops", tags=["ops"])


class TakeoverRequest(BaseModel):
    enabled: bool = True


class OpsReplyRequest(BaseModel):
    text: str = Field(..., min_length=1)


class SyncNdrRequest(BaseModel):
    max_pages: int = Field(default=1, ge=1, le=40)
    per_page: int = Field(default=50, ge=1, le=50)
    start_conversations: bool = False


@router.get("/shipments")
async def list_shipments(
    request: Request,
    reason_code: str | None = Query(default=None),
    status: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
):
    db = request.app.state.db
    clauses: list[str] = []
    params: list = []
    if reason_code and reason_code != "all":
        clauses.append("s.reason_code = ?")
        params.append(reason_code)
    if status and status != "all":
        clauses.append("s.resolution_status = ?")
        params.append(status)
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(s.awb LIKE ? OR s.brand LIKE ? OR s.customer_name LIKE ?)")
        params.extend([like, like, like])

    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(limit)
    sql = f"""
        SELECT s.awb, s.ndr_id, s.brand, s.reason_code, s.courier_remark, s.attempt_no,
               s.payment_mode, s.cod_amount, s.customer_name, s.customer_phone_masked,
               s.preferred_language, s.address_city, s.address_pincode, s.tms_status,
               s.next_attempt_date, s.next_attempt_slot, s.payment_link, s.opted_out,
               s.resolution_status, s.resolved_action, s.resolved_at, s.updated_at,
               (SELECT c.id FROM conversations c WHERE c.awb = s.awb ORDER BY c.created_at DESC LIMIT 1) AS latest_conversation_id,
               (SELECT c.human_takeover FROM conversations c WHERE c.awb = s.awb ORDER BY c.created_at DESC LIMIT 1) AS human_takeover,
               (SELECT c.escalated_to_ops FROM conversations c WHERE c.awb = s.awb ORDER BY c.created_at DESC LIMIT 1) AS escalated_to_ops
        FROM shipments s
        {where}
        ORDER BY s.updated_at DESC
        LIMIT ?
    """
    with db.connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"items": [dict(r) for r in rows]}


@router.get("/shipments/{awb}")
async def get_shipment_detail(awb: str, request: Request):
    db = request.app.state.db
    with db.connect() as conn:
        ship = conn.execute(
            "SELECT awb, ndr_id, brand, reason_code, courier_remark, attempt_no, attempted_at, "
            "payment_mode, cod_amount, customer_name, customer_phone_masked, preferred_language, "
            "address_line1, address_landmark, address_city, address_pincode, tms_status, "
            "next_attempt_date, next_attempt_slot, payment_link, opted_out, resolution_status, "
            "resolved_action, resolved_at, created_at, updated_at FROM shipments WHERE awb = ?",
            (awb,),
        ).fetchone()
        if not ship:
            raise HTTPException(status_code=404, detail="Shipment not found")
        timeline = conn.execute(
            "SELECT event, detail, source, event_at FROM timeline_events WHERE awb = ? ORDER BY event_at ASC, id ASC",
            (awb,),
        ).fetchall()
        outbox = conn.execute(
            "SELECT idempotency_key, action, status, attempts, last_error, updated_at "
            "FROM pending_writes WHERE awb = ? ORDER BY id DESC",
            (awb,),
        ).fetchall()
        convs = conn.execute(
            "SELECT id, language, state, pending_action, reminder_sent, escalated_to_ops, "
            "escalation_reason, human_takeover, opted_out, closed, created_at, updated_at "
            "FROM conversations WHERE awb = ? ORDER BY created_at DESC",
            (awb,),
        ).fetchall()
        conv_list = []
        for c in convs:
            msgs = conn.execute(
                "SELECT id, sender, text, intent, created_at FROM messages WHERE conversation_id = ? ORDER BY id ASC",
                (c["id"],),
            ).fetchall()
            cd = dict(c)
            cd["messages"] = [dict(m) for m in msgs]
            conv_list.append(cd)
    return {
        "shipment": dict(ship),
        "timeline": [dict(t) for t in timeline],
        "outbox": [dict(o) for o in outbox],
        "conversations": conv_list,
    }


@router.post("/conversations/{conversation_id}/takeover")
async def set_human_takeover(conversation_id: str, payload: TakeoverRequest, request: Request):
    db = request.app.state.db
    now = utc_now_iso()
    with db.connect() as conn:
        conv = conn.execute("SELECT awb FROM conversations WHERE id = ?", (conversation_id,)).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        conn.execute(
            "UPDATE conversations SET human_takeover = ?, updated_at = ? WHERE id = ?",
            (1 if payload.enabled else 0, now, conversation_id),
        )
        conn.execute(
            "INSERT INTO timeline_events (awb, event, detail, source, event_at) VALUES (?, ?, ?, 'ops', ?)",
            (
                conv["awb"],
                "HUMAN_TAKEOVER_ON" if payload.enabled else "HUMAN_TAKEOVER_OFF",
                f"Conversation {conversation_id}",
                now,
            ),
        )
    return {"conversation_id": conversation_id, "human_takeover": payload.enabled}


@router.post("/conversations/{conversation_id}/reply")
async def ops_reply(conversation_id: str, payload: OpsReplyRequest, request: Request):
    db = request.app.state.db
    now = utc_now_iso()
    with db.connect() as conn:
        conv = conn.execute(
            "SELECT awb, opted_out FROM conversations WHERE id = ?", (conversation_id,)
        ).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        opt = conn.execute("SELECT 1 FROM opt_outs WHERE awb = ?", (conv["awb"],)).fetchone()
        if conv["opted_out"] or opt:
            raise HTTPException(
                status_code=409, detail="Cannot message an opted-out customer (STOP)"
            )
        conn.execute(
            "UPDATE conversations SET human_takeover = 1, updated_at = ? WHERE id = ?",
            (now, conversation_id),
        )
        conn.execute(
            "INSERT INTO messages (conversation_id, sender, text, intent, created_at) VALUES (?, 'ops', ?, 'OPS_REPLY', ?)",
            (conversation_id, payload.text.strip(), now),
        )
    return {"ok": True, "conversation_id": conversation_id}


@router.get("/metrics")
async def get_metrics(request: Request):
    db = request.app.state.db
    with db.connect() as conn:
        total_shipments = conn.execute("SELECT COUNT(*) AS cnt FROM shipments").fetchone()["cnt"]
        contacted = conn.execute("SELECT COUNT(DISTINCT awb) AS cnt FROM conversations").fetchone()["cnt"]
        resolved = conn.execute(
            "SELECT COUNT(*) AS cnt FROM shipments WHERE resolution_status = 'resolved'"
        ).fetchone()["cnt"]
        rto = conn.execute(
            "SELECT COUNT(*) AS cnt FROM shipments WHERE resolution_status = 'rto'"
        ).fetchone()["cnt"]
        opted_out = conn.execute(
            "SELECT COUNT(*) AS cnt FROM shipments WHERE resolution_status = 'opted_out'"
        ).fetchone()["cnt"]
        escalated = conn.execute(
            "SELECT COUNT(*) AS cnt FROM shipments WHERE resolution_status = 'escalated'"
        ).fetchone()["cnt"]
        res_times_rows = conn.execute(
            "SELECT created_at, resolved_at FROM shipments WHERE resolution_status = 'resolved' AND resolved_at IS NOT NULL"
        ).fetchall()
        total_ai_cost = conn.execute(
            "SELECT COALESCE(SUM(estimated_cost_inr), 0.0) AS total FROM ai_usage"
        ).fetchone()["total"]
        by_reason = conn.execute(
            "SELECT reason_code, COUNT(*) AS cnt FROM shipments GROUP BY reason_code"
        ).fetchall()
        by_status = conn.execute(
            "SELECT resolution_status, COUNT(*) AS cnt FROM shipments GROUP BY resolution_status"
        ).fetchall()

    durations_sec: list[float] = []
    for r in res_times_rows:
        try:
            t0 = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(r["resolved_at"].replace("Z", "+00:00"))
            durations_sec.append(max(0.0, (t1 - t0).total_seconds()))
        except Exception:
            pass

    median_resolution_sec = median(durations_sec) if durations_sec else None
    rescued_pct = (resolved / contacted * 100.0) if contacted > 0 else 0.0
    cost_per_rescued = (total_ai_cost / resolved) if resolved > 0 else 0.0

    return {
        "total_shipments": total_shipments,
        "contacted_count": contacted,
        "resolved_count": resolved,
        "rto_count": rto,
        "opted_out_count": opted_out,
        "escalated_count": escalated,
        "rescued_percentage": round(rescued_pct, 1),
        "median_resolution_seconds": round(median_resolution_sec, 1) if median_resolution_sec is not None else None,
        "total_ai_cost_inr": round(total_ai_cost, 4),
        "cost_per_rescued_inr": round(cost_per_rescued, 4),
        "by_reason": {r["reason_code"]: r["cnt"] for r in by_reason},
        "by_status": {r["resolution_status"]: r["cnt"] for r in by_status},
    }


@router.post("/sync-ndrs")
async def sync_ndrs(payload: SyncNdrRequest, request: Request):
    tms = request.app.state.tms_client
    orch = request.app.state.orchestrator
    if not request.app.state.settings.tms_api_key:
        raise HTTPException(
            status_code=400, detail="TMS_API_KEY is not configured in environment"
        )
    try:
        ndrs = await tms.fetch_all_ndrs(
            status="open", per_page=payload.per_page, max_pages=payload.max_pages
        )
    except TmsError as exc:
        raise HTTPException(status_code=502, detail=f"TMS sync failed: {exc}") from exc

    started = 0
    for ndr in ndrs:
        if payload.start_conversations:
            orch.start_conversation(ndr, eval_mode=False)
            started += 1
        else:
            orch.upsert_shipment_from_ndr(ndr)

    return {"synced": len(ndrs), "conversations_started": started}
