"""Exact evaluation hook routes required by the Dellivery challenge harness.

Routes (enabled only when EVAL_MODE=true):
- POST /api/eval/conversations
  Request:  {"awb": "...", "tms_api_key": "..."}
  Response: {"conversation_id": "...", "messages": [{"text": "..."}]}
- POST /api/eval/conversations/{id}/messages
  Request:  {"text": "..."}
  Response: {"messages": [{"text": "..."}]}
"""

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from app.tms.client import TmsAuthError, TmsError

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalStartRequest(BaseModel):
    awb: str = Field(..., min_length=1)
    tms_api_key: str = Field(..., min_length=1)


class EvalMessageOut(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageOut]


class EvalSendMessageRequest(BaseModel):
    text: str


class EvalSendMessageResponse(BaseModel):
    messages: list[EvalMessageOut]


def _ensure_eval_enabled(request: Request) -> None:
    if not request.app.state.settings.eval_mode:
        raise HTTPException(status_code=404, detail="Evaluation mode is disabled")


@router.post("/conversations", response_model=EvalStartResponse)
async def start_eval_conversation(
    payload: EvalStartRequest, request: Request
) -> EvalStartResponse:
    _ensure_eval_enabled(request)
    tms_client = request.app.state.tms_client
    orchestrator = request.app.state.orchestrator

    try:
        ndr = await tms_client.get_ndr_by_awb(payload.awb, api_key=payload.tms_api_key)
    except TmsAuthError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except TmsError as exc:
        raise HTTPException(status_code=502, detail=f"TMS error: {exc}") from exc

    if ndr is None:
        raise HTTPException(status_code=404, detail=f"No NDR found for AWB {payload.awb}")

    started = orchestrator.start_conversation(
        ndr, eval_mode=True, tms_api_key=payload.tms_api_key
    )
    return EvalStartResponse(
        conversation_id=started["conversation_id"],
        messages=[EvalMessageOut(text=m["text"]) for m in started["messages"]],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=EvalSendMessageResponse)
async def send_eval_message(
    conversation_id: str, payload: EvalSendMessageRequest, request: Request
) -> EvalSendMessageResponse:
    _ensure_eval_enabled(request)
    orchestrator = request.app.state.orchestrator
    try:
        result = await orchestrator.handle_customer_message(conversation_id, payload.text)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    # Returns strictly AFTER agent processing and any required TMS write-back finish.
    return EvalSendMessageResponse(
        messages=[EvalMessageOut(text=m["text"]) for m in result["messages"]]
    )
