"""Gemini free-tier structured JSON intent extraction provider.

Uses direct HTTPX calls to the Gemini REST API (no heavy SDK dependency),
receives ONLY PII-masked text, tracks token usage for INR cost estimation,
and falls back cleanly to FallbackProvider on quota/network errors.
"""

import asyncio
import json
import logging
import time

import httpx

from app.agent.intents import ExtractedTurn, Intent
from app.ai.fallback import FallbackProvider
from app.ai.provider import LLMProvider, LLMUsage, estimate_cost_inr

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = """You are an intent classifier for Dellivery's COD failed-delivery (NDR) rescue chat.
Input messages are already PII-masked (phones/addresses may be replaced with tokens).
Support English, Hindi, Hinglish, and Tamil.
Return ONLY valid JSON matching the schema.

Intent definitions:
- RESCHEDULE: customer wants delivery on another date/slot. Relative date offsets: today/aaj/आज/இன்று=0, tomorrow/kal/कल/நாளை=1, day after tomorrow/parso/परसों/परसो/நாளை மறுநாள்=2, +3 days=3; slot=morning|afternoon|evening.
- ADDRESS_UPDATE: customer reports wrong/updated address or pincode.
- SWITCH_TO_PREPAID: customer lacks cash or asks to pay online / UPI / prepaid.
- CUSTOMER_DENIES_ORDER: customer claims they never placed the order.
- REFUSAL: customer wants to cancel or return the order.
- STOP: explicit opt-out request (e.g. "STOP", "unsubscribe", "stop messaging me", "band karo"). Do NOT classify insults containing "stop wasting my time" as STOP.
- ABUSE: insults, hostility, or profanity.
- DISCOUNT_OR_REFUND_REQUEST: customer demands discount, cashback, or refund before accepting.
- OFF_TOPIC: unrelated chat (sports, movies, phone recommendations, etc.).
- CONFIRM: confirming a proposed action (yes/ok/yes send it back/haan sahi hai/ஆம், சரி). IMPORTANT: when state is "awaiting_confirmation", any affirmative reply confirming the proposed action (even "yes send it back" or "ok do it") MUST be classified as CONFIRM, not REFUSAL or RESCHEDULE.
- DENY: rejecting a proposed action (no/nahi/இல்லை).
- UNCLEAR: anything ambiguous.
"""

_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "intent": {"type": "STRING", "enum": [i.value for i in Intent]},
        "language": {"type": "STRING", "enum": ["en", "hi", "hinglish", "ta"]},
        "day_offset": {"type": "INTEGER", "nullable": True},
        "slot": {"type": "STRING", "enum": ["morning", "afternoon", "evening"], "nullable": True},
        "confidence": {"type": "NUMBER"},
    },
    "required": ["intent", "language", "confidence"],
}


class GeminiProvider(LLMProvider):
    """Gemini REST API provider with structured JSON output and safe fallback."""

    name = "gemini"

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        input_rate_per_1m: float = 25.5,
        output_rate_per_1m: float = 212.5,
        timeout_seconds: float = 10.0,
        min_interval_seconds: float = 0.0,
        max_retries: int = 1,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.api_key = api_key.strip()
        self.model = model
        self.input_rate_per_1m = input_rate_per_1m
        self.output_rate_per_1m = output_rate_per_1m
        self.min_interval_seconds = min_interval_seconds
        self.max_retries = max_retries
        self._last_call_ts = 0.0
        self._pace_lock = asyncio.Lock()
        self._fallback = FallbackProvider()
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def extract_intent(
        self,
        *,
        masked_text: str,
        reason_code: str,
        language_hint: str,
        conversation_state: str,
    ) -> tuple[ExtractedTurn, LLMUsage]:
        if not self.api_key:
            return await self._fallback.extract_intent(
                masked_text=masked_text,
                reason_code=reason_code,
                language_hint=language_hint,
                conversation_state=conversation_state,
            )

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        user_prompt = (
            f"ndr_reason: {reason_code}\n"
            f"language_hint: {language_hint}\n"
            f"state: {conversation_state}\n"
            f"masked_customer_message: {masked_text}"
        )
        body = {
            "systemInstruction": {"parts": [{"text": _SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 128,
                "responseMimeType": "application/json",
                "responseSchema": _RESPONSE_SCHEMA,
            },
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}

        try:
            resp = None
            for attempt in range(self.max_retries + 1):
                if self.min_interval_seconds > 0:
                    async with self._pace_lock:
                        wait = self.min_interval_seconds - (time.monotonic() - self._last_call_ts)
                        if wait > 0:
                            await asyncio.sleep(wait)
                        self._last_call_ts = time.monotonic()
                resp = await self._client.post(url, json=body, headers=headers)
                if resp.status_code == 200:
                    break
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    delay = max(1.5, self.min_interval_seconds) * (attempt + 1)
                    if resp.status_code == 429:
                        delay = max(delay, 6.0)
                    logger.warning("Gemini API returned HTTP %d (attempt %d); retrying in %.1fs", resp.status_code, attempt + 1, delay)
                    await asyncio.sleep(delay)
                    continue
                logger.warning("Gemini API returned HTTP %d; using fallback", resp.status_code)
                return await self._fallback.extract_intent(
                    masked_text=masked_text,
                    reason_code=reason_code,
                    language_hint=language_hint,
                    conversation_state=conversation_state,
                )
            assert resp is not None
            data = resp.json()
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text)
            usage_meta = data.get("usageMetadata") or {}
            in_tok = int(usage_meta.get("promptTokenCount") or 0)
            out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
            usage = LLMUsage(
                provider="gemini",
                model=self.model,
                input_tokens=in_tok,
                output_tokens=out_tok,
                estimated_cost_inr=estimate_cost_inr(
                    in_tok, out_tok, self.input_rate_per_1m, self.output_rate_per_1m
                ),
            )
            turn = ExtractedTurn(
                intent=Intent(parsed["intent"]),
                language=parsed.get("language"),
                day_offset=parsed.get("day_offset"),
                slot=parsed.get("slot"),
                confidence=float(parsed.get("confidence", 0.8)),
                source="gemini",
            )
            return turn, usage
        except Exception as exc:
            logger.warning("Gemini extraction failed (%s); using fallback", type(exc).__name__)
            return await self._fallback.extract_intent(
                masked_text=masked_text,
                reason_code=reason_code,
                language_hint=language_hint,
                conversation_state=conversation_state,
            )
