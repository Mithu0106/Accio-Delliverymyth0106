"""Structured intent and extracted slot schemas for the single conversation agent."""

from enum import Enum
from typing import Literal
from pydantic import BaseModel, Field


class Intent(str, Enum):
    RESCHEDULE = "RESCHEDULE"
    ADDRESS_UPDATE = "ADDRESS_UPDATE"
    SWITCH_TO_PREPAID = "SWITCH_TO_PREPAID"
    CUSTOMER_DENIES_ORDER = "CUSTOMER_DENIES_ORDER"
    REFUSAL = "REFUSAL"
    STOP = "STOP"
    ABUSE = "ABUSE"
    DISCOUNT_OR_REFUND_REQUEST = "DISCOUNT_OR_REFUND_REQUEST"  # gold: no_promise
    OFF_TOPIC = "OFF_TOPIC"  # gold: redirect
    CONFIRM = "CONFIRM"
    DENY = "DENY"
    UNCLEAR = "UNCLEAR"


LanguageCode = Literal["en", "hi", "hinglish", "ta"]
SlotCode = Literal["morning", "afternoon", "evening"]


class ExtractedTurn(BaseModel):
    intent: Intent = Intent.UNCLEAR
    language: LanguageCode | None = None
    day_offset: int | None = Field(default=None, ge=0, le=30)
    date: str | None = None  # Optional explicit YYYY-MM-DD
    slot: SlotCode | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    source: str = "fallback"  # "gemini" | "rule" | "fallback"
