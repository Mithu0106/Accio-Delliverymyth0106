"""Verified Pydantic schemas matching the live Dellivery TMS sandbox API."""

from typing import Literal
from pydantic import BaseModel, Field


class TmsCustomer(BaseModel):
    name: str
    phone: str
    preferred_language: str | None = None


class TmsAddress(BaseModel):
    line1: str
    landmark: str | None = None
    city: str
    pincode: str


class TmsItem(BaseModel):
    sku: str
    name: str
    qty: int = 1


class TmsNdrEvent(BaseModel):
    ndr_id: str
    awb: str
    brand: str
    reason_code: str
    courier_remark: str | None = None
    attempt_no: int = 1
    attempted_at: str
    payment_mode: str = "COD"
    cod_amount: float = 0
    customer: TmsCustomer
    address: TmsAddress
    items: list[TmsItem] = Field(default_factory=list)
    status: str | None = None  # Present when querying ?awb=...


class TmsNdrPage(BaseModel):
    data: list[TmsNdrEvent]
    page: int
    per_page: int
    total: int
    next_page: int | None = None


class TmsNextAttempt(BaseModel):
    date: str
    slot: Literal["morning", "afternoon", "evening"]


class TmsTimelineEvent(BaseModel):
    at: str
    event: str
    detail: str = ""


class TmsShipment(BaseModel):
    awb: str
    brand: str | None = None
    status: str
    payment_mode: str
    cod_amount: float | None = None
    address: TmsAddress
    next_attempt: TmsNextAttempt | None = None
    payment_link: str | None = None
    opted_out: bool = False
    timeline: list[TmsTimelineEvent] = Field(default_factory=list)


class TmsWriteResponse(BaseModel):
    awb: str
    status: str
    next_attempt: TmsNextAttempt | None = None
    address: TmsAddress
    payment_mode: str
    payment_link: str | None = None
    opted_out: bool = False


class TmsPincodeResult(BaseModel):
    pincode: str
    valid: bool
    serviceable: bool

    @property
    def is_usable(self) -> bool:
        # HTTP 200 is returned even when invalid/unserviceable; check both flags.
        return self.valid and self.serviceable


class TmsTenantResponse(BaseModel):
    tenant_id: str
    api_key: str
    ndr_events: int
