"""Tests for TMS HTTPX client, rate limiting, retries, outbox recovery, and log redaction."""

import asyncio
import json

import httpx
import pytest

from app.db import Database
from app.security_logging import redact_sensitive
from app.tms.client import (
    PerKeyRateLimiter,
    TmsClient,
    TmsConflictError,
    TmsValidationError,
)
from app.tms.writeback import WritebackService


async def _noop_sleep(_seconds: float) -> None:
    return None


@pytest.mark.asyncio
async def test_pagination_fetches_all_pages():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.params.get("page"))
        page = int(request.url.params["page"])
        if page == 1:
            return httpx.Response(200, json={
                "data": [{
                    "ndr_id": "NDR1", "awb": "DLV1", "brand": "boAt",
                    "reason_code": "ADDRESS_ISSUE", "attempt_no": 1,
                    "attempted_at": "2026-12-22T00:00:00Z", "payment_mode": "COD",
                    "cod_amount": 500,
                    "customer": {"name": "A", "phone": "9876543210", "preferred_language": "en"},
                    "address": {"line1": "1 Main", "city": "Mumbai", "pincode": "400013"},
                    "items": [],
                }],
                "page": 1, "per_page": 1, "total": 2, "next_page": 2,
            })
        return httpx.Response(200, json={
            "data": [{
                "ndr_id": "NDR2", "awb": "DLV2", "brand": "Plum",
                "reason_code": "COD_NOT_READY", "attempt_no": 1,
                "attempted_at": "2026-12-22T00:00:00Z", "payment_mode": "COD",
                "cod_amount": 300,
                "customer": {"name": "B", "phone": "9876543211", "preferred_language": "hi"},
                "address": {"line1": "2 Main", "city": "Delhi", "pincode": "110033"},
                "items": [],
            }],
            "page": 2, "per_page": 1, "total": 2, "next_page": None,
        })

    client = TmsClient(default_api_key="test-key", transport=httpx.MockTransport(handler), sleep_fn=_noop_sleep)
    try:
        items = await client.fetch_all_ndrs(per_page=1)
        assert [i.awb for i in items] == ["DLV1", "DLV2"]
        assert calls == ["1", "2"]
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_pincode_http_200_checks_booleans():
    def handler(request: httpx.Request) -> httpx.Response:
        pin = request.url.path.split("/")[-1]
        if pin == "400013":
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": True})
        if pin == "999999":
            return httpx.Response(200, json={"pincode": pin, "valid": True, "serviceable": False})
        return httpx.Response(200, json={"pincode": pin, "valid": False, "serviceable": False})

    client = TmsClient(default_api_key="k", transport=httpx.MockTransport(handler), sleep_fn=_noop_sleep)
    try:
        assert (await client.check_pincode("400013")).is_usable is True
        assert (await client.check_pincode("999999")).is_usable is False
        assert (await client.check_pincode("12345")).is_usable is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_retries_500_and_429_with_retry_after():
    attempts = 0
    slept = []

    async def fake_sleep(s: float):
        slept.append(s)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(500, json={"error": {"code": "INTERNAL", "message": "boom"}})
        if attempts == 2:
            return httpx.Response(429, headers={"Retry-After": "1.5"}, json={"error": {"code": "RATE_LIMIT", "message": "slow down"}})
        return httpx.Response(200, json={"pincode": "400013", "valid": True, "serviceable": True})

    client = TmsClient(default_api_key="k", transport=httpx.MockTransport(handler), sleep_fn=fake_sleep)
    try:
        res = await client.check_pincode("400013")
        assert res.is_usable is True
        assert attempts == 3
        assert len(slept) == 2
        assert slept[1] == pytest.approx(1.5, rel=0.01)
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_lost_write_response_recovered_via_get_without_double_post():
    post_count = 0
    idem_keys = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal post_count
        if request.method == "POST" and request.url.path.endswith("/reattempt"):
            post_count += 1
            idem_keys.append(request.headers.get("Idempotency-Key"))
            # Simulate server committing the write, then HTTP response getting dropped.
            raise httpx.ReadTimeout("connection dropped after commit")
        if request.method == "GET" and request.url.path.endswith("/DLV99"):
            return httpx.Response(200, json={
                "awb": "DLV99",
                "status": "REATTEMPT_SCHEDULED",
                "payment_mode": "COD",
                "address": {"line1": "10 Road", "city": "Mumbai", "pincode": "400013"},
                "next_attempt": {"date": "2026-12-23", "slot": "morning"},
                "opted_out": False,
                "timeline": [],
            })
        return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "missing"}})

    db = Database(":memory:")
    client = TmsClient(default_api_key="k", transport=httpx.MockTransport(handler), sleep_fn=_noop_sleep)
    wb = WritebackService(db, client)
    try:
        result = await wb.execute(
            awb="DLV99",
            action="reattempt",
            payload={"date": "2026-12-23", "slot": "morning", "note": "test"},
        )
        assert result["status"] == "REATTEMPT_SCHEDULED"
        assert result["verified"] is True
        assert post_count == 1  # Never double-posted!
        assert idem_keys[0] and idem_keys[0].startswith("dlv-DLV99-reattempt-")

        # Repeating the exact same logical write hits SQLite outbox dedupe (0 extra HTTP calls).
        result2 = await wb.execute(
            awb="DLV99",
            action="reattempt",
            payload={"date": "2026-12-23", "slot": "morning", "note": "test"},
        )
        assert result2["idempotency_key"] == result["idempotency_key"]
        assert post_count == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_write_errors_409_and_422_surface_typed():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/rto"):
            return httpx.Response(409, json={"error": {"code": "OPTED_OUT", "message": "Customer opted out"}})
        return httpx.Response(422, json={"error": {"code": "NOT_SERVICEABLE", "message": "No service"}})

    db = Database(":memory:")
    client = TmsClient(default_api_key="k", transport=httpx.MockTransport(handler), sleep_fn=_noop_sleep)
    wb = WritebackService(db, client)
    try:
        with pytest.raises(TmsConflictError) as exc1:
            await wb.execute(awb="DLV1", action="rto", payload={"reason": "refused"})
        assert exc1.value.code == "OPTED_OUT"

        with pytest.raises(TmsValidationError) as exc2:
            await wb.execute(awb="DLV2", action="address", payload={"line1": "x", "landmark": "y", "city": "z", "pincode": "999999"})
        assert exc2.value.code == "NOT_SERVICEABLE"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_per_key_rate_limiter_scopes_keys_independently():
    limiter = PerKeyRateLimiter(max_requests=2, window_seconds=0.25)
    await limiter.acquire("key-a")
    await limiter.acquire("key-a")
    t0 = asyncio.get_running_loop().time()
    # Different key must not block behind key-a
    await limiter.acquire("key-b")
    assert (asyncio.get_running_loop().time() - t0) < 0.1
    # Third request for key-a waits for the window
    await limiter.acquire("key-a")
    assert (asyncio.get_running_loop().time() - t0) >= 0.18


def test_redact_sensitive_strips_tokens_and_phones():
    sample = 'Authorization: Bearer secret_abc123 api_key="gem_xyz" phone=9876543210 +91 9123456789'
    out = redact_sensitive(sample)
    assert "secret_abc123" not in out
    assert "gem_xyz" not in out
    assert "9876543210" not in out
    assert "9123456789" not in out
    assert "[REDACTED]" in out
    assert "[PHONE]" in out
