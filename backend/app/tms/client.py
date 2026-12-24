"""Resilient async HTTPX client for the Dellivery TMS API.

Features:
- Per-API-key sliding-window rate limiter (stays safely under 30 req/min/key).
- Honors HTTP 429 Retry-After headers.
- Retries transient 5xx and connection/timeout errors with exponential backoff + jitter.
- Sends Idempotency-Key on every write request (safe retries without double-booking).
- Surfaces structured TMS errors (401, 409 OPTED_OUT, 422 BAD_DATE / NOT_SERVICEABLE).
"""

import asyncio
import hashlib
import logging
import random
import time
from collections import deque
from typing import Any

import httpx

from app.tms.schemas import (
    TmsNdrEvent,
    TmsNdrPage,
    TmsPincodeResult,
    TmsShipment,
    TmsTenantResponse,
    TmsWriteResponse,
)

logger = logging.getLogger(__name__)


class TmsError(Exception):
    def __init__(self, message: str, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class TmsAuthError(TmsError):
    pass


class TmsRateLimitError(TmsError):
    pass


class TmsConflictError(TmsError):
    pass


class TmsValidationError(TmsError):
    pass


class TmsNotFoundError(TmsError):
    pass


class TmsTransportUncertainError(TmsError):
    """Raised when a write request failed after transmission (outcome unknown)."""


class PerKeyRateLimiter:
    """Async sliding-window limiter enforcing max_requests per window_seconds per key hash."""

    def __init__(self, max_requests: int = 28, window_seconds: float = 60.0):
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._buckets: dict[str, deque[float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _key_id(self, api_key: str) -> str:
        return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:12]

    async def acquire(self, api_key: str) -> None:
        kid = self._key_id(api_key)
        lock = self._locks.setdefault(kid, asyncio.Lock())
        async with lock:
            bucket = self._buckets.setdefault(kid, deque())
            while True:
                now = time.monotonic()
                cutoff = now - self.window_seconds
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
                if len(bucket) < self.max_requests:
                    bucket.append(now)
                    return
                wait_for = max(0.05, (bucket[0] + self.window_seconds) - now)
                await asyncio.sleep(wait_for)


class TmsClient:
    """Async TMS client safe to share across requests and multi-tenant eval keys."""

    def __init__(
        self,
        base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net",
        default_api_key: str = "",
        max_rpm: int = 28,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.25,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter: PerKeyRateLimiter | None = None,
        sleep_fn=None,
    ):
        self.base_url = base_url.rstrip("/")
        self.default_api_key = default_api_key
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self._rate_limiter = rate_limiter or PerKeyRateLimiter(max_requests=max_rpm)
        self._sleep = sleep_fn or asyncio.sleep
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _resolve_key(self, api_key: str | None) -> str:
        key = (api_key or self.default_api_key).strip()
        if not key:
            raise TmsAuthError("Missing TMS API key", status_code=401, code="MISSING_KEY")
        return key

    def _parse_error(self, resp: httpx.Response) -> tuple[str, str]:
        try:
            body = resp.json()
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                err = body["error"]
                return str(err.get("code", "UNKNOWN")), str(err.get("message", resp.text))
            return "HTTP_ERROR", str(body)
        except Exception:
            return "HTTP_ERROR", resp.text[:300]

    def _backoff(self, attempt: int) -> float:
        exp = self.base_backoff_seconds * (2 ** attempt)
        jitter = random.uniform(0.0, exp * 0.5)
        return min(8.0, exp + jitter)

    async def _request(
        self,
        method: str,
        path: str,
        *,
        api_key: str | None = None,
        requires_auth: bool = True,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {"Accept": "application/json"}
        resolved_key = ""
        if requires_auth:
            resolved_key = self._resolve_key(api_key)
            headers["Authorization"] = f"Bearer {resolved_key}"

        is_write = method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
        if is_write and requires_auth:
            if not idempotency_key:
                raise ValueError("Write requests to TMS must include an Idempotency-Key")
            headers["Idempotency-Key"] = idempotency_key

        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if requires_auth:
                await self._rate_limiter.acquire(resolved_key)
            try:
                resp = await self._client.request(
                    method,
                    path,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                logger.warning("TMS %s %s transport error (attempt %d): %s", method, path, attempt + 1, type(exc).__name__)
                if is_write and requires_auth:
                    # Outcome may already be committed server-side; let outbox verify first.
                    raise TmsTransportUncertainError(
                        f"Transport failure during {method} {path}: {type(exc).__name__}"
                    ) from exc
                if attempt < self.max_retries:
                    await self._sleep(self._backoff(attempt))
                    continue
                raise TmsError(f"TMS request failed after retries: {type(exc).__name__}") from exc

            if 200 <= resp.status_code < 300:
                return resp.json() if resp.content else {}

            code, msg = self._parse_error(resp)

            if resp.status_code == 429:
                retry_after_raw = resp.headers.get("Retry-After", "")
                try:
                    wait = max(0.05, min(60.0, float(retry_after_raw)))
                except ValueError:
                    wait = self._backoff(attempt)
                if attempt < self.max_retries:
                    logger.warning("TMS 429 on %s %s; waiting %.2fs", method, path, wait)
                    await self._sleep(wait)
                    continue
                raise TmsRateLimitError(msg, status_code=429, code=code)

            if resp.status_code >= 500:
                if attempt < self.max_retries:
                    wait = self._backoff(attempt)
                    logger.warning("TMS %d on %s %s (attempt %d); retrying in %.2fs", resp.status_code, method, path, attempt + 1, wait)
                    await self._sleep(wait)
                    continue
                if is_write and requires_auth:
                    raise TmsTransportUncertainError(msg, status_code=resp.status_code, code=code)
                raise TmsError(msg, status_code=resp.status_code, code=code)

            if resp.status_code == 401:
                raise TmsAuthError(msg, status_code=401, code=code)
            if resp.status_code == 404:
                raise TmsNotFoundError(msg, status_code=404, code=code)
            if resp.status_code == 409:
                raise TmsConflictError(msg, status_code=409, code=code)
            if resp.status_code in (400, 422):
                raise TmsValidationError(msg, status_code=resp.status_code, code=code)
            raise TmsError(msg, status_code=resp.status_code, code=code)

        raise TmsError(f"TMS request exhausted retries: {last_exc}")

    # --- Sandbox helpers ---
    async def create_sandbox_tenant(self, name: str) -> TmsTenantResponse:
        data = await self._request(
            "POST", "/v1/sandbox/tenants", requires_auth=False, json_body={"name": name}
        )
        return TmsTenantResponse.model_validate(data)

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str,
        customer_name: str,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsNdrEvent:
        data = await self._request(
            "POST",
            "/v1/sandbox/ndr",
            api_key=api_key,
            json_body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
            idempotency_key=idempotency_key,
        )
        return TmsNdrEvent.model_validate(data)

    # --- Reads ---
    async def list_ndrs(
        self,
        *,
        status: str = "open",
        page: int = 1,
        per_page: int = 50,
        api_key: str | None = None,
    ) -> TmsNdrPage:
        data = await self._request(
            "GET",
            "/v1/ndr",
            api_key=api_key,
            params={"status": status, "page": page, "per_page": per_page},
        )
        return TmsNdrPage.model_validate(data)

    async def fetch_all_ndrs(
        self,
        *,
        status: str = "open",
        per_page: int = 50,
        max_pages: int | None = None,
        api_key: str | None = None,
    ) -> list[TmsNdrEvent]:
        events: list[TmsNdrEvent] = []
        page: int | None = 1
        fetched_pages = 0
        while page is not None:
            if max_pages is not None and fetched_pages >= max_pages:
                break
            res = await self.list_ndrs(status=status, page=page, per_page=per_page, api_key=api_key)
            events.extend(res.data)
            fetched_pages += 1
            page = res.next_page
        return events

    async def get_ndr_by_awb(self, awb: str, *, api_key: str | None = None) -> TmsNdrEvent | None:
        data = await self._request("GET", "/v1/ndr", api_key=api_key, params={"awb": awb})
        page = TmsNdrPage.model_validate(data)
        return page.data[0] if page.data else None

    async def get_shipment(self, awb: str, *, api_key: str | None = None) -> TmsShipment:
        data = await self._request("GET", f"/v1/shipments/{awb}", api_key=api_key)
        return TmsShipment.model_validate(data)

    async def check_pincode(self, pincode: str, *, api_key: str | None = None) -> TmsPincodeResult:
        data = await self._request("GET", f"/v1/pincodes/{pincode}", api_key=api_key)
        return TmsPincodeResult.model_validate(data)

    # --- Writes (always require Idempotency-Key) ---
    async def schedule_reattempt(
        self,
        awb: str,
        *,
        date: str,
        slot: str,
        note: str,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsWriteResponse:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/reattempt",
            api_key=api_key,
            json_body={"date": date, "slot": slot, "note": note},
            idempotency_key=idempotency_key,
        )
        return TmsWriteResponse.model_validate(data)

    async def update_address(
        self,
        awb: str,
        *,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsWriteResponse:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/address",
            api_key=api_key,
            json_body={
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key=idempotency_key,
        )
        return TmsWriteResponse.model_validate(data)

    async def switch_to_prepaid(
        self,
        awb: str,
        *,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsWriteResponse:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/payment-mode",
            api_key=api_key,
            json_body={"mode": "prepaid"},
            idempotency_key=idempotency_key,
        )
        return TmsWriteResponse.model_validate(data)

    async def mark_rto(
        self,
        awb: str,
        *,
        reason: str,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsWriteResponse:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/rto",
            api_key=api_key,
            json_body={"reason": reason},
            idempotency_key=idempotency_key,
        )
        return TmsWriteResponse.model_validate(data)

    async def opt_out(
        self,
        awb: str,
        *,
        idempotency_key: str,
        api_key: str | None = None,
    ) -> TmsWriteResponse:
        data = await self._request(
            "POST",
            f"/v1/shipments/{awb}/opt-out",
            api_key=api_key,
            json_body={},
            idempotency_key=idempotency_key,
        )
        return TmsWriteResponse.model_validate(data)
