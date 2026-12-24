"""Contract tests for exact /api/eval/conversations* routes and ops/takeover API."""

import json
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient

from app.ai.fallback import FallbackProvider
from app.config import Settings
from app.main import create_app
from app.tms.client import TmsClient

IST = timezone(timedelta(hours=5, minutes=30))
FIXED_TUE = datetime(2026, 12, 22, 12, 0, tzinfo=IST)


def _eval_tms_transport():
    state = {"shipments": {}}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        auth = request.headers.get("Authorization", "")
        if auth != "Bearer eval-secret-key":
            return httpx.Response(401, json={"error": {"code": "UNAUTHORIZED", "message": "bad key"}})

        if path == "/v1/ndr" and request.url.params.get("awb") == "DLV_E1":
            return httpx.Response(200, json={
                "data": [{
                    "ndr_id": "NDR_E1",
                    "awb": "DLV_E1",
                    "brand": "boAt",
                    "reason_code": "CUSTOMER_NOT_REACHABLE",
                    "courier_remark": "no answer",
                    "attempt_no": 1,
                    "attempted_at": "2026-12-22T05:00:00Z",
                    "payment_mode": "COD",
                    "cod_amount": 649,
                    "customer": {"name": "Raj", "phone": "9876543210", "preferred_language": "en"},
                    "address": {"line1": "10 Road", "city": "Mumbai", "pincode": "400013"},
                    "items": [],
                    "status": "open",
                }],
                "page": 1, "per_page": 1, "total": 1, "next_page": None,
            })

        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[1] == "shipments":
            awb = parts[2]
            ship = state["shipments"].setdefault(awb, {
                "awb": awb, "status": "NDR", "payment_mode": "COD",
                "address": {"line1": "10 Road", "city": "Mumbai", "pincode": "400013"},
                "next_attempt": None, "payment_link": None, "opted_out": False, "timeline": [],
            })
            if request.method == "GET":
                return httpx.Response(200, json=ship)
            if request.method == "POST" and parts[3] == "reattempt":
                body = json.loads(request.content.decode())
                ship["status"] = "REATTEMPT_SCHEDULED"
                ship["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
                return httpx.Response(200, json=ship)
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "not found"}})

    return httpx.MockTransport(handler), state


def test_exact_eval_routes_and_writeback_before_response():
    transport, state = _eval_tms_transport()
    cfg = Settings(database_path=":memory:", eval_mode=True, llm_provider="fallback")
    tms = TmsClient(transport=transport)
    app = create_app(cfg, tms_client=tms, llm_provider=FallbackProvider(), reference_now_fn=lambda: FIXED_TUE)

    with TestClient(app) as client:
        # 1. Start eval conversation
        r0 = client.post(
            "/api/eval/conversations",
            json={"awb": "DLV_E1", "tms_api_key": "eval-secret-key"},
        )
        assert r0.status_code == 200
        body0 = r0.json()
        assert set(body0.keys()) == {"conversation_id", "messages"}
        assert len(body0["messages"]) == 1 and "text" in body0["messages"][0]
        cid = body0["conversation_id"]

        # 2. Customer sends reschedule request
        r1 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Tomorrow morning please"},
        )
        assert r1.status_code == 200
        assert set(r1.json().keys()) == {"messages"}

        # 3. Customer confirms -> TMS MUST already be updated before HTTP returns!
        r2 = client.post(
            f"/api/eval/conversations/{cid}/messages",
            json={"text": "Yes, correct"},
        )
        assert r2.status_code == 200
        assert state["shipments"]["DLV_E1"]["status"] == "REATTEMPT_SCHEDULED"
        assert state["shipments"]["DLV_E1"]["next_attempt"] == {"date": "2026-12-23", "slot": "morning"}

        # 4. Ops metrics & detail reflect the resolved shipment
        metrics = client.get("/api/ops/metrics").json()
        assert metrics["contacted_count"] == 1
        assert metrics["resolved_count"] == 1
        assert metrics["rescued_percentage"] == 100.0
        assert "eval-secret-key" not in str(client.get("/api/ops/shipments/DLV_E1").json())


def test_eval_routes_disabled_when_flag_false():
    cfg = Settings(database_path=":memory:", eval_mode=False, llm_provider="fallback")
    tms = TmsClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={})))
    app = create_app(cfg, tms_client=tms, llm_provider=FallbackProvider())
    with TestClient(app) as client:
        r = client.post("/api/eval/conversations", json={"awb": "X", "tms_api_key": "K"})
        assert r.status_code == 404


def test_chat_stop_option_trigger_and_message_option():
    cfg = Settings(database_path=":memory:", eval_mode=True, llm_provider="fallback")
    tms = TmsClient(transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={})))
    app = create_app(cfg, tms_client=tms, llm_provider=FallbackProvider())
    with TestClient(app) as client:
        c1 = client.post("/api/chat/start", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"}).json()
        cid1 = c1["conversation_id"]
        res = client.post(f"/api/chat/{cid1}/stop").json()
        assert res["opted_out"] is True
        assert res["last_action"] == "opt_out"
        assert res["messages"][-1]["sender"] == "bot"

        # Option-type message on /messages also triggers STOP cleanly
        c2 = client.post("/api/chat/start", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "hinglish"}).json()
        cid2 = c2["conversation_id"]
        res2 = client.post(f"/api/chat/{cid2}/messages", json={"option": "stop"}).json()
        assert res2["opted_out"] is True
        assert res2["last_action"] == "opt_out"
