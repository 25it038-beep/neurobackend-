"""Centralized AI Gateway endpoints (OpenAI-compatible chat completions + model catalog)."""
from fastapi import APIRouter, Depends, Header
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from typing import Optional

from app.api.deps import AuthContext, get_auth_context
from app.core.config import Settings, get_settings
from app.db.session import get_db, get_session_factory
from app.schemas import ChatCompletionRequest
from app.services.ai_gateway import (
    execute_non_streaming,
    execute_streaming,
    list_accessible_models,
    prepare_gateway_request,
)

router = APIRouter(prefix="/ai", tags=["ai"])


@router.get("/models")
def get_models(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    return {"data": list_accessible_models(db, ctx.user)}


@router.post("/chat/completions")
async def chat_completions(
    body: ChatCompletionRequest,
    x_request_id: Optional[str] = Header(default=None, alias="X-Request-Id"),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    payload = body.model_dump(exclude_none=True)
    req_id = body.request_id or x_request_id
    gw_ctx = prepare_gateway_request(
        db,
        user=ctx.user,
        device_id=ctx.device_id,
        payload=payload,
        settings=settings,
        request_id=req_id,
    )
    if gw_ctx["stream"]:
        return StreamingResponse(
            execute_streaming(get_session_factory(), gw_ctx),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
                "X-Request-Id": gw_ctx["request_id"],
            },
        )
    return await execute_non_streaming(db, gw_ctx)
