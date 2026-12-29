"""Centralized AI Gateway service.

Enforces:
- User entitlement & model tier access
- Rate limits (Redis sliding window)
- Atomic token reservation before calling upstream provider
- Encrypted provider key lookup (never sent to desktop)
- Streaming (SSE) & non-streaming OpenAI-compatible completions
- Provider cost tracking & accurate token settlement
- Automatic reservation release on upstream errors or client disconnects
"""
import json
import math
import time
from collections.abc import AsyncIterator
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, ForbiddenError, NotFoundError, RateLimitError
from app.core.logging import get_logger
from app.core.rate_limit import get_rate_limiter
from app.core.security import decrypt_secret
from app.db.base import new_id, utcnow
from app.models.entities import AIModel, AIProvider, AIRequest, Plan, RateLimitConfig, User
from app.services.auth import get_active_subscription
from app.services.tokens import release_reservation, reserve_tokens, settle_reservation

logger = get_logger("neuro.gateway")


def estimate_prompt_tokens(messages: list[dict[str, Any]], tools: Optional[list[dict[str, Any]]] = None) -> int:
    chars = 0
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    if part.get("type") == "text":
                        chars += len(str(part.get("text", "")))
                    elif part.get("type") == "image_url":
                        chars += 1200  # rough vision token overhead
        if msg.get("tool_calls"):
            chars += len(json.dumps(msg["tool_calls"]))
    if tools:
        chars += len(json.dumps(tools))
    # ~4 chars per token + framing overhead
    return max(16, math.ceil(chars / 4) + len(messages) * 6)


def compute_charge(model: AIModel, prompt_tokens: int, completion_tokens: int) -> tuple[int, float]:
    neuro_tokens = max(
        1,
        math.ceil(
            prompt_tokens * float(model.input_token_multiplier)
            + completion_tokens * float(model.output_token_multiplier)
        ),
    )
    provider_cost_usd = (
        (prompt_tokens / 1_000_000.0) * float(model.input_cost_per_1m_usd)
        + (completion_tokens / 1_000_000.0) * float(model.output_cost_per_1m_usd)
    )
    return neuro_tokens, round(provider_cost_usd, 8)


def _effective_limits(db: Session, plan: Optional[Plan]) -> tuple[int, int]:
    plan_code = plan.code if plan else "free"
    cfg = db.scalar(select(RateLimitConfig).where(RateLimitConfig.scope == f"plan:{plan_code}"))
    if cfg:
        return cfg.requests_per_minute, cfg.tokens_per_minute
    if plan:
        return plan.rpm_limit, plan.tpm_limit
    return 15, 60_000


def list_accessible_models(db: Session, user: User) -> list[dict[str, Any]]:
    _, plan = get_active_subscription(db, user.id)
    allowed_tiers = set(plan.allowed_tiers if plan else ["free"])
    if user.role in {"admin", "superadmin"}:
        allowed_tiers = {"free", "pro", "ultra"}

    rows = db.scalars(
        select(AIModel)
        .join(AIProvider, AIModel.provider_id == AIProvider.id)
        .where(AIModel.enabled.is_(True), AIProvider.enabled.is_(True))
        .order_by(AIModel.is_default.desc(), AIModel.tier.asc(), AIModel.display_name.asc())
    ).all()
    out = []
    for m in rows:
        provider = db.get(AIProvider, m.provider_id)
        out.append(
            {
                "id": m.model_id,
                "display_name": m.display_name,
                "provider": provider.slug if provider else "unknown",
                "tier": m.tier,
                "accessible": m.tier in allowed_tiers,
                "context_window": m.context_window,
                "supports_tools": m.supports_tools,
                "supports_vision": m.supports_vision,
                "supports_streaming": m.supports_streaming,
                "input_token_multiplier": m.input_token_multiplier,
                "output_token_multiplier": m.output_token_multiplier,
                "is_default": m.is_default,
            }
        )
    return out


def prepare_gateway_request(
    db: Session,
    *,
    user: User,
    device_id: Optional[str],
    payload: dict[str, Any],
    settings: Settings,
    request_id: Optional[str] = None,
) -> dict[str, Any]:
    req_id = (request_id or "").strip()[:80] or f"req_{new_id().replace('-', '')[:24]}"
    model_id = str(payload.get("model") or "").strip()
    if not model_id:
        default_model = db.scalar(
            select(AIModel).where(AIModel.enabled.is_(True), AIModel.is_default.is_(True))
        )
        if not default_model:
            raise NotFoundError("No default AI model is currently configured.")
        model = default_model
    else:
        model = db.scalar(select(AIModel).where(AIModel.model_id == model_id, AIModel.enabled.is_(True)))
        if not model:
            raise NotFoundError(f"Model '{model_id}' is not available.", code="model_not_found")

    provider = db.get(AIProvider, model.provider_id)
    if not provider or not provider.enabled:
        raise AppError("AI provider for this model is currently disabled.", status_code=503, code="provider_unavailable")

    _, plan = get_active_subscription(db, user.id)
    allowed_tiers = set(plan.allowed_tiers if plan else ["free"])
    if user.role in {"admin", "superadmin"}:
        allowed_tiers = {"free", "pro", "ultra"}
    if model.tier not in allowed_tiers:
        raise ForbiddenError(
            f"Model '{model.display_name}' requires the {model.tier.upper()} plan or higher.",
            code="plan_upgrade_required",
        )

    messages = payload.get("messages") or []
    if not isinstance(messages, list) or not messages:
        raise AppError("Request must include at least one message.")

    tools = payload.get("tools")
    requested_max = payload.get("max_tokens") or payload.get("max_completion_tokens") or 16_384
    max_tokens = min(int(requested_max), settings.max_output_tokens_cap)
    est_prompt = estimate_prompt_tokens(messages, tools)
    est_completion = min(max_tokens, 4096)
    reserve_amount = max(
        settings.min_token_reservation,
        math.ceil(
            est_prompt * float(model.input_token_multiplier)
            + est_completion * float(model.output_token_multiplier)
        ),
    )

    rpm_limit, tpm_limit = _effective_limits(db, plan)
    limiter = get_rate_limiter()
    ok_rpm, _, retry_after = limiter.check_rpm(f"ai:{user.id}", rpm_limit)
    if not ok_rpm:
        raise RateLimitError(f"AI request rate limit exceeded ({rpm_limit}/min).", retry_after=retry_after)
    ok_tpm, retry_tpm = limiter.check_tpm(f"ai:{user.id}", est_prompt + est_completion, tpm_limit)
    if not ok_tpm:
        raise RateLimitError(f"Token throughput limit exceeded ({tpm_limit} TPM).", retry_after=retry_tpm)

    api_key = decrypt_secret(provider.api_key_encrypted, settings) if provider.api_key_encrypted else ""
    if not api_key and provider.provider_type != "custom":
        raise AppError(
            "AI provider credentials are not configured on the server yet.",
            status_code=503,
            code="provider_key_missing",
        )

    reservation = reserve_tokens(
        db,
        user_id=user.id,
        request_id=req_id,
        amount=reserve_amount,
        ttl_seconds=settings.reservation_ttl_seconds,
    )

    stream = bool(payload.get("stream", False))
    ai_req = AIRequest(
        user_id=user.id,
        device_id=device_id,
        provider_id=provider.id,
        model_id=model.model_id,
        reservation_id=reservation.id,
        request_id=req_id,
        status="started",
        stream=stream,
        prompt_tokens=est_prompt,
    )
    db.add(ai_req)
    db.commit()

    upstream_body: dict[str, Any] = {
        "model": model.upstream_model_id,
        "messages": messages,
        "temperature": payload.get("temperature", 0.4),
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if stream:
        upstream_body["stream_options"] = {"include_usage": True}
    if tools and model.supports_tools:
        upstream_body["tools"] = tools
        if payload.get("tool_choice") is not None:
            upstream_body["tool_choice"] = payload["tool_choice"]

    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json" if stream else "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if isinstance(provider.extra_headers, dict):
        for k, v in provider.extra_headers.items():
            headers[str(k)] = str(v)

    return {
        "request_id": req_id,
        "ai_request_id": ai_req.id,
        "reservation_id": reservation.id,
        "provider_url": f"{provider.base_url.rstrip('/')}/chat/completions",
        "timeout": float(provider.timeout_seconds or 120),
        "headers": headers,
        "body": upstream_body,
        "model": model,
        "est_prompt": est_prompt,
        "stream": stream,
    }


def _finalize_success(
    db: Session,
    *,
    ctx: dict[str, Any],
    prompt_tokens: int,
    completion_tokens: int,
    started_at: float,
) -> tuple[int, float]:
    model: AIModel = ctx["model"]
    pt = max(0, int(prompt_tokens))
    ct = max(0, int(completion_tokens))
    neuro_tokens, cost_usd = compute_charge(model, pt, ct)
    settle_reservation(
        db,
        reservation_id=ctx["reservation_id"],
        actual_tokens=neuro_tokens,
        description=f"AI chat completion ({model.model_id})",
    )
    ai_req = db.get(AIRequest, ctx["ai_request_id"])
    if ai_req:
        ai_req.status = "completed"
        ai_req.prompt_tokens = pt
        ai_req.completion_tokens = ct
        ai_req.total_tokens = pt + ct
        ai_req.neuro_tokens_charged = neuro_tokens
        ai_req.provider_cost_usd = cost_usd
        ai_req.latency_ms = int((time.perf_counter() - started_at) * 1000)
        ai_req.completed_at = utcnow()
        db.commit()
    return neuro_tokens, cost_usd


def _finalize_failure(
    db: Session,
    *,
    ctx: dict[str, Any],
    error_code: str,
    error_message: str,
    started_at: float,
) -> None:
    try:
        release_reservation(db, reservation_id=ctx["reservation_id"], reason=f"Upstream error: {error_code}")
    except Exception:
        pass
    ai_req = db.get(AIRequest, ctx["ai_request_id"])
    if ai_req:
        ai_req.status = "failed"
        ai_req.error_code = error_code[:64]
        ai_req.error_message = error_message[:500]
        ai_req.latency_ms = int((time.perf_counter() - started_at) * 1000)
        ai_req.completed_at = utcnow()
        db.commit()


async def execute_non_streaming(db: Session, ctx: dict[str, Any]) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=ctx["timeout"]) as client:
            resp = await client.post(ctx["provider_url"], headers=ctx["headers"], json=ctx["body"])
        if resp.status_code >= 400:
            detail = resp.text[:300]
            _finalize_failure(db, ctx=ctx, error_code=f"upstream_{resp.status_code}", error_message=detail, started_at=started)
            raise AppError(
                f"AI provider returned HTTP {resp.status_code}.",
                status_code=502 if resp.status_code >= 500 else resp.status_code,
                code="upstream_error",
            )
        data = resp.json()
        usage = data.get("usage") or {}
        pt = int(usage.get("prompt_tokens") or ctx["est_prompt"])
        ct = int(usage.get("completion_tokens") or 0)
        if ct == 0:
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            ct = max(1, math.ceil(len(str(content)) / 4))
        neuro_tokens, cost_usd = _finalize_success(
            db, ctx=ctx, prompt_tokens=pt, completion_tokens=ct, started_at=started
        )
        data.setdefault("usage", {})
        data["usage"]["prompt_tokens"] = pt
        data["usage"]["completion_tokens"] = ct
        data["usage"]["total_tokens"] = pt + ct
        data["neuro"] = {
            "request_id": ctx["request_id"],
            "tokens_charged": neuro_tokens,
            "provider_cost_usd": cost_usd,
        }
        return data
    except AppError:
        raise
    except Exception as exc:
        _finalize_failure(db, ctx=ctx, error_code="gateway_exception", error_message=str(exc), started_at=started)
        raise AppError("Failed to communicate with AI provider.", status_code=502, code="upstream_unavailable") from exc


async def execute_streaming(db_factory, ctx: dict[str, Any]) -> AsyncIterator[str]:
    """Stream SSE chunks from upstream provider and settle usage in an independent DB session."""
    started = time.perf_counter()
    prompt_tokens = ctx["est_prompt"]
    completion_chars = 0
    completion_tokens = 0
    settled = False

    try:
        async with httpx.AsyncClient(timeout=ctx["timeout"]) as client:
            async with client.stream("POST", ctx["provider_url"], headers=ctx["headers"], json=ctx["body"]) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode("utf-8", errors="ignore")[:300]
                    with db_factory() as db:
                        _finalize_failure(
                            db,
                            ctx=ctx,
                            error_code=f"upstream_{resp.status_code}",
                            error_message=body,
                            started_at=started,
                        )
                    settled = True
                    yield f"data: {json.dumps({'error': {'message': f'AI provider returned HTTP {resp.status_code}', 'code': 'upstream_error'}})}\n\n"
                    yield "data: [DONE]\n\n"
                    return

                async for line in resp.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("data:"):
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        try:
                            chunk = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        usage = chunk.get("usage")
                        if isinstance(usage, dict):
                            if usage.get("prompt_tokens") is not None:
                                prompt_tokens = int(usage["prompt_tokens"])
                            if usage.get("completion_tokens") is not None:
                                completion_tokens = int(usage["completion_tokens"])
                        choices = chunk.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            if isinstance(delta.get("content"), str):
                                completion_chars += len(delta["content"])
                            if isinstance(delta.get("reasoning_content"), str):
                                completion_chars += len(delta["reasoning_content"])
                            if delta.get("tool_calls"):
                                completion_chars += len(json.dumps(delta["tool_calls"]))
                        yield f"data: {json.dumps(chunk)}\n\n"

        final_ct = completion_tokens if completion_tokens > 0 else max(1, math.ceil(completion_chars / 4))
        with db_factory() as db:
            neuro_tokens, _ = _finalize_success(
                db, ctx=ctx, prompt_tokens=prompt_tokens, completion_tokens=final_ct, started_at=started
            )
        settled = True
        meta_event = {
            "neuro": {
                "request_id": ctx["request_id"],
                "prompt_tokens": prompt_tokens,
                "completion_tokens": final_ct,
                "tokens_charged": neuro_tokens,
            }
        }
        yield f"data: {json.dumps(meta_event)}\n\n"
        yield "data: [DONE]\n\n"
    except Exception as exc:
        logger.warning("Streaming gateway error", extra={"extra_data": {"request_id": ctx["request_id"], "error": str(exc)}})
        if not settled:
            with db_factory() as db:
                _finalize_failure(
                    db,
                    ctx=ctx,
                    error_code="stream_error",
                    error_message=str(exc),
                    started_at=started,
                )
            settled = True
        yield f"data: {json.dumps({'error': {'message': 'AI stream interrupted.', 'code': 'stream_error'}})}\n\n"
        yield "data: [DONE]\n\n"
    finally:
        if not settled:
            with db_factory() as db:
                _finalize_failure(
                    db,
                    ctx=ctx,
                    error_code="client_disconnect",
                    error_message="Client disconnected before completion",
                    started_at=started,
                )
