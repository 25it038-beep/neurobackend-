"""RBAC-protected Admin Control Center API routes.

All metrics are derived directly from live database tables — zero fabricated stats.
"""
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, require_admin, require_superadmin
from app.core.config import Settings, get_settings
from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.security import encrypt_secret, mask_secret
from app.db.base import new_id, utcnow
from app.db.session import get_db
from app.models.entities import (
    AIModel,
    AIProvider,
    AIRequest,
    AppRelease,
    AuditLog,
    Device,
    Payment,
    Plan,
    RateLimitConfig,
    Subscription,
    TokenLedgerEntry,
    TokenWallet,
    User,
    WebhookEvent,
)
from app.schemas import (
    AdminModelCreateRequest,
    AdminModelUpdateRequest,
    AdminProviderCreateRequest,
    AdminProviderUpdateRequest,
    AdminRateLimitUpdateRequest,
    AdminRefundRequest,
    AdminReleaseCreateRequest,
    AdminReleaseUpdateRequest,
    AdminTokenAdjustRequest,
    AdminUserUpdateRequest,
    PresignUploadRequest,
)
from app.services.audit import log_audit
from app.services.auth import get_active_subscription
from app.services.billing import refund_payment
from app.services.storage import presign_upload_url
from app.services.tokens import credit_tokens, get_wallet_snapshot

router = APIRouter(prefix="/admin", tags=["admin"])


@router.get("/overview")
def get_overview(ctx: AuthContext = Depends(require_admin), db: Session = Depends(get_db)):
    now = utcnow()
    day_ago = now - timedelta(days=1)
    week_ago = now - timedelta(days=7)
    month_ago = now - timedelta(days=30)

    total_users = db.scalar(select(func.count(User.id))) or 0
    active_users_24h = db.scalar(
        select(func.count(func.distinct(AIRequest.user_id))).where(AIRequest.created_at >= day_ago)
    ) or 0
    active_users_7d = db.scalar(
        select(func.count(func.distinct(User.id))).where(User.last_login_at >= week_ago)
    ) or 0
    active_devices = db.scalar(
        select(func.count(Device.id)).where(Device.revoked_at.is_(None))
    ) or 0

    # Active subscriptions breakdown by plan
    sub_rows = db.execute(
        select(Plan.code, func.count(Subscription.id))
        .join(Plan, Subscription.plan_id == Plan.id)
        .where(Subscription.status == "active", Subscription.current_period_end >= now)
        .group_by(Plan.code)
    ).all()
    subs_by_plan = {code: int(cnt) for code, cnt in sub_rows}

    total_requests = db.scalar(select(func.count(AIRequest.id))) or 0
    requests_30d = db.scalar(
        select(func.count(AIRequest.id)).where(AIRequest.created_at >= month_ago)
    ) or 0
    tokens_consumed_30d = db.scalar(
        select(func.coalesce(func.sum(AIRequest.neuro_tokens_charged), 0)).where(
            AIRequest.status == "completed", AIRequest.created_at >= month_ago
        )
    ) or 0
    provider_cost_30d = db.scalar(
        select(func.coalesce(func.sum(AIRequest.provider_cost_usd), 0.0)).where(
            AIRequest.status == "completed", AIRequest.created_at >= month_ago
        )
    ) or 0.0

    gross_revenue_paise = db.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise - Payment.refunded_paise), 0)).where(
            Payment.status.in_(["captured", "partially_refunded"])
        )
    ) or 0
    revenue_30d_paise = db.scalar(
        select(func.coalesce(func.sum(Payment.amount_paise - Payment.refunded_paise), 0)).where(
            Payment.status.in_(["captured", "partially_refunded"]),
            Payment.created_at >= month_ago,
        )
    ) or 0

    published_releases = db.scalar(
        select(func.count(AppRelease.id)).where(AppRelease.is_published.is_(True))
    ) or 0
    enabled_providers = db.scalar(
        select(func.count(AIProvider.id)).where(AIProvider.enabled.is_(True))
    ) or 0
    enabled_models = db.scalar(
        select(func.count(AIModel.id)).where(AIModel.enabled.is_(True))
    ) or 0

    return {
        "users": {
            "total": int(total_users),
            "active_ai_24h": int(active_users_24h),
            "active_login_7d": int(active_users_7d),
            "active_devices": int(active_devices),
        },
        "subscriptions": {
            "by_plan": subs_by_plan,
            "total_active": sum(subs_by_plan.values()),
        },
        "ai": {
            "total_requests": int(total_requests),
            "requests_30d": int(requests_30d),
            "tokens_consumed_30d": int(tokens_consumed_30d),
            "provider_cost_usd_30d": round(float(provider_cost_30d), 6),
            "enabled_providers": int(enabled_providers),
            "enabled_models": int(enabled_models),
        },
        "revenue": {
            "net_total_paise": int(gross_revenue_paise),
            "net_30d_paise": int(revenue_30d_paise),
            "currency": "INR",
        },
        "releases": {
            "published": int(published_releases),
        },
    }


@router.get("/users")
def list_users(
    search: str = Query(default="", max_length=120),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(User).order_by(User.created_at.desc())
    if search.strip():
        needle = f"%{search.strip().lower()}%"
        stmt = stmt.where((func.lower(User.email).like(needle)) | (func.lower(User.full_name).like(needle)))
    total = db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    users = db.scalars(stmt.offset(offset).limit(limit)).all()

    items = []
    for u in users:
        sub, plan = get_active_subscription(db, u.id)
        wallet = db.get(TokenWallet, u.id)
        items.append(
            {
                "id": u.id,
                "email": u.email,
                "full_name": u.full_name,
                "role": u.role,
                "status": u.status,
                "plan_code": plan.code if plan else "free",
                "plan_name": plan.name if plan else "Free",
                "subscription_status": sub.status if sub else "active",
                "subscription_balance": int(wallet.subscription_balance) if wallet else 0,
                "purchased_balance": int(wallet.purchased_balance) if wallet else 0,
                "created_at": u.created_at,
                "last_login_at": u.last_login_at,
            }
        )
    return {"total": int(total), "items": items}


@router.patch("/users/{user_id}")
def update_user(
    user_id: str,
    body: AdminUserUpdateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if not target:
        raise NotFoundError("User not found.")
    before = {"status": target.status, "role": target.role}
    if body.role is not None and body.role != target.role:
        if ctx.user.role != "superadmin":
            raise AppError("Only superadmins can change user roles.", status_code=403, code="forbidden")
        target.role = body.role
    if body.status is not None:
        if target.id == ctx.user.id and body.status == "suspended":
            raise AppError("Cannot suspend your own account.")
        target.status = body.status
    log_audit(
        db,
        action="admin.user_updated",
        actor=ctx.user,
        target_type="user",
        target_id=target.id,
        ip_address=ctx.ip_address,
        before=before,
        after={"status": target.status, "role": target.role},
    )
    db.commit()
    return {"ok": True, "id": target.id, "status": target.status, "role": target.role}


@router.get("/subscriptions")
def list_subscriptions(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(Subscription, User, Plan)
        .join(User, Subscription.user_id == User.id)
        .join(Plan, Subscription.plan_id == Plan.id)
        .order_by(Subscription.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": sub.id,
                "user_id": user.id,
                "user_email": user.email,
                "plan_code": plan.code,
                "plan_name": plan.name,
                "status": sub.status,
                "provider": sub.provider,
                "current_period_start": sub.current_period_start,
                "current_period_end": sub.current_period_end,
                "cancel_at_period_end": sub.cancel_at_period_end,
                "created_at": sub.created_at,
            }
            for sub, user, plan in rows
        ]
    }


@router.post("/tokens/adjust")
def adjust_tokens(
    body: AdminTokenAdjustRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    target = db.get(User, body.user_id)
    if not target:
        raise NotFoundError("Target user not found.")
    idem = body.idempotency_key or f"admin-adj:{ctx.user.id}:{new_id()}"
    credit_tokens(
        db,
        user_id=target.id,
        bucket=body.bucket,
        amount=body.amount,
        entry_type="admin_adjustment",
        idempotency_key=idem,
        description=f"Admin adjustment: {body.reason}",
        reference_type="admin",
        reference_id=ctx.user.id,
        commit=False,
    )
    log_audit(
        db,
        action="admin.tokens_adjusted",
        actor=ctx.user,
        target_type="user",
        target_id=target.id,
        ip_address=ctx.ip_address,
        after={"bucket": body.bucket, "amount": body.amount, "reason": body.reason, "idempotency_key": idem},
    )
    db.commit()
    return {"ok": True, "wallet": get_wallet_snapshot(db, target.id)}


@router.get("/ai-usage")
def list_ai_usage(
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(AIRequest, User.email)
        .join(User, AIRequest.user_id == User.id)
        .order_by(AIRequest.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "request_id": r.request_id,
                "user_email": email,
                "model_id": r.model_id,
                "status": r.status,
                "stream": r.stream,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "neuro_tokens_charged": int(r.neuro_tokens_charged),
                "provider_cost_usd": float(r.provider_cost_usd),
                "latency_ms": r.latency_ms,
                "error_code": r.error_code,
                "created_at": r.created_at,
            }
            for r, email in rows
        ]
    }


@router.get("/payments")
def list_payments(
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = db.execute(
        select(Payment, User.email)
        .join(User, Payment.user_id == User.id)
        .order_by(Payment.created_at.desc())
        .limit(limit)
    ).all()
    webhooks = db.scalars(
        select(WebhookEvent).order_by(WebhookEvent.received_at.desc()).limit(50)
    ).all()
    return {
        "items": [
            {
                "id": p.id,
                "user_email": email,
                "kind": p.kind,
                "reference_code": p.reference_code,
                "razorpay_order_id": p.razorpay_order_id,
                "razorpay_payment_id": p.razorpay_payment_id,
                "amount_paise": int(p.amount_paise),
                "refunded_paise": int(p.refunded_paise),
                "currency": p.currency,
                "mode": p.mode,
                "status": p.status,
                "tokens_granted": int(p.tokens_granted),
                "fulfilled_at": p.fulfilled_at,
                "created_at": p.created_at,
            }
            for p, email in rows
        ],
        "webhooks": [
            {
                "id": w.id,
                "event_id": w.event_id,
                "event_type": w.event_type,
                "signature_valid": w.signature_valid,
                "status": w.status,
                "error_message": w.error_message,
                "received_at": w.received_at,
            }
            for w in webhooks
        ],
    }


@router.post("/payments/{payment_id}/refund")
async def admin_refund(
    payment_id: str,
    body: AdminRefundRequest,
    ctx: AuthContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    payment = db.get(Payment, payment_id)
    if not payment:
        raise NotFoundError("Payment not found.")
    updated = await refund_payment(
        db,
        payment=payment,
        amount_paise=body.amount_paise,
        actor=ctx.user,
        settings=settings,
        reason=body.reason,
        revoke_tokens=body.revoke_tokens,
    )
    return {"ok": True, "status": updated.status, "refunded_paise": int(updated.refunded_paise)}


# ---- Providers ----

@router.get("/providers")
def list_providers(ctx: AuthContext = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(AIProvider).order_by(AIProvider.priority.asc(), AIProvider.name.asc())).all()
    return {
        "items": [
            {
                "id": p.id,
                "slug": p.slug,
                "name": p.name,
                "provider_type": p.provider_type,
                "base_url": p.base_url,
                "has_api_key": bool(p.api_key_encrypted),
                "api_key_hint": p.api_key_hint,
                "enabled": p.enabled,
                "priority": p.priority,
                "timeout_seconds": p.timeout_seconds,
                "max_retries": p.max_retries,
                "updated_at": p.updated_at,
            }
            for p in rows
        ]
    }


@router.post("/providers", status_code=201)
def create_provider(
    body: AdminProviderCreateRequest,
    ctx: AuthContext = Depends(require_superadmin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    if db.scalar(select(AIProvider).where(AIProvider.slug == body.slug)):
        raise ConflictError("A provider with this slug already exists.")
    raw_key = body.api_key.strip()
    provider = AIProvider(
        slug=body.slug,
        name=body.name,
        provider_type=body.provider_type,
        base_url=body.base_url.rstrip("/"),
        api_key_encrypted=encrypt_secret(raw_key, settings) if raw_key else "",
        api_key_hint=mask_secret(raw_key) if raw_key else "",
        enabled=body.enabled,
        priority=body.priority,
        timeout_seconds=body.timeout_seconds,
        max_retries=body.max_retries,
    )
    db.add(provider)
    log_audit(
        db,
        action="admin.provider_created",
        actor=ctx.user,
        target_type="ai_provider",
        target_id=body.slug,
        ip_address=ctx.ip_address,
        after={"slug": body.slug, "name": body.name, "base_url": body.base_url, "has_key": bool(raw_key)},
    )
    db.commit()
    return {"ok": True, "id": provider.id, "slug": provider.slug}


@router.patch("/providers/{provider_id}")
def update_provider(
    provider_id: str,
    body: AdminProviderUpdateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    provider = db.get(AIProvider, provider_id)
    if not provider:
        raise NotFoundError("Provider not found.")
    if body.name is not None:
        provider.name = body.name
    if body.base_url is not None:
        provider.base_url = body.base_url.rstrip("/")
    if body.api_key is not None:
        raw_key = body.api_key.strip()
        if raw_key:
            provider.api_key_encrypted = encrypt_secret(raw_key, settings)
            provider.api_key_hint = mask_secret(raw_key)
        else:
            provider.api_key_encrypted = ""
            provider.api_key_hint = ""
    if body.enabled is not None:
        provider.enabled = body.enabled
    if body.priority is not None:
        provider.priority = body.priority
    if body.timeout_seconds is not None:
        provider.timeout_seconds = body.timeout_seconds
    if body.max_retries is not None:
        provider.max_retries = body.max_retries

    log_audit(
        db,
        action="admin.provider_updated",
        actor=ctx.user,
        target_type="ai_provider",
        target_id=provider.id,
        ip_address=ctx.ip_address,
        after={"enabled": provider.enabled, "priority": provider.priority, "key_rotated": body.api_key is not None},
    )
    db.commit()
    return {"ok": True, "id": provider.id, "api_key_hint": provider.api_key_hint, "enabled": provider.enabled}


# ---- Models ----

@router.get("/models")
def list_admin_models(ctx: AuthContext = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.execute(
        select(AIModel, AIProvider.name, AIProvider.slug)
        .join(AIProvider, AIModel.provider_id == AIProvider.id)
        .order_by(AIModel.is_default.desc(), AIModel.tier.asc(), AIModel.display_name.asc())
    ).all()
    return {
        "items": [
            {
                "id": m.id,
                "provider_id": m.provider_id,
                "provider_name": pname,
                "provider_slug": pslug,
                "model_id": m.model_id,
                "upstream_model_id": m.upstream_model_id,
                "display_name": m.display_name,
                "tier": m.tier,
                "input_cost_per_1m_usd": m.input_cost_per_1m_usd,
                "output_cost_per_1m_usd": m.output_cost_per_1m_usd,
                "input_token_multiplier": m.input_token_multiplier,
                "output_token_multiplier": m.output_token_multiplier,
                "context_window": m.context_window,
                "supports_tools": m.supports_tools,
                "supports_vision": m.supports_vision,
                "supports_streaming": m.supports_streaming,
                "enabled": m.enabled,
                "is_default": m.is_default,
            }
            for m, pname, pslug in rows
        ]
    }


@router.post("/models", status_code=201)
def create_model(
    body: AdminModelCreateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not db.get(AIProvider, body.provider_id):
        raise NotFoundError("Provider not found.")
    if db.scalar(select(AIModel).where(AIModel.model_id == body.model_id)):
        raise ConflictError("A model with this model_id already exists.")
    if body.is_default:
        for existing in db.scalars(select(AIModel).where(AIModel.is_default.is_(True))).all():
            existing.is_default = False
    model = AIModel(**body.model_dump())
    db.add(model)
    log_audit(
        db,
        action="admin.model_created",
        actor=ctx.user,
        target_type="ai_model",
        target_id=body.model_id,
        ip_address=ctx.ip_address,
        after={"model_id": body.model_id, "tier": body.tier, "enabled": body.enabled},
    )
    db.commit()
    return {"ok": True, "id": model.id, "model_id": model.model_id}


@router.patch("/models/{model_pk}")
def update_model(
    model_pk: str,
    body: AdminModelUpdateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    model = db.get(AIModel, model_pk)
    if not model:
        raise NotFoundError("Model not found.")
    updates = body.model_dump(exclude_none=True)
    if updates.get("is_default") is True:
        for existing in db.scalars(select(AIModel).where(AIModel.is_default.is_(True))).all():
            existing.is_default = False
    for k, v in updates.items():
        setattr(model, k, v)
    log_audit(
        db,
        action="admin.model_updated",
        actor=ctx.user,
        target_type="ai_model",
        target_id=model.model_id,
        ip_address=ctx.ip_address,
        after=updates,
    )
    db.commit()
    return {"ok": True, "id": model.id}


# ---- Rate limits ----

@router.get("/rate-limits")
def list_rate_limits(ctx: AuthContext = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(RateLimitConfig).order_by(RateLimitConfig.scope.asc())).all()
    return {
        "items": [
            {
                "id": r.id,
                "scope": r.scope,
                "requests_per_minute": r.requests_per_minute,
                "tokens_per_minute": r.tokens_per_minute,
                "concurrent_requests": r.concurrent_requests,
                "description": r.description,
                "updated_at": r.updated_at,
            }
            for r in rows
        ]
    }


@router.patch("/rate-limits/{scope}")
def update_rate_limit(
    scope: str,
    body: AdminRateLimitUpdateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    row = db.scalar(select(RateLimitConfig).where(RateLimitConfig.scope == scope))
    if not row:
        raise NotFoundError("Rate limit scope not found.")
    before = {"rpm": row.requests_per_minute, "tpm": row.tokens_per_minute, "conc": row.concurrent_requests}
    row.requests_per_minute = body.requests_per_minute
    row.tokens_per_minute = body.tokens_per_minute
    row.concurrent_requests = body.concurrent_requests
    if body.description is not None:
        row.description = body.description
    row.updated_by = ctx.user.id
    log_audit(
        db,
        action="admin.rate_limit_updated",
        actor=ctx.user,
        target_type="rate_limit",
        target_id=scope,
        ip_address=ctx.ip_address,
        before=before,
        after={"rpm": row.requests_per_minute, "tpm": row.tokens_per_minute, "conc": row.concurrent_requests},
    )
    db.commit()
    return {"ok": True, "scope": scope}


# ---- Releases ----

@router.get("/releases")
def list_releases(ctx: AuthContext = Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.scalars(select(AppRelease).order_by(AppRelease.created_at.desc())).all()
    return {
        "items": [
            {
                "id": r.id,
                "version": r.version,
                "channel": r.channel,
                "platform": r.platform,
                "arch": r.arch,
                "file_name": r.file_name,
                "object_key": r.object_key,
                "download_url": r.download_url,
                "file_size": int(r.file_size),
                "sha256": r.sha256,
                "authenticode_signed": r.authenticode_signed,
                "authenticode_thumbprint": r.authenticode_thumbprint,
                "mandatory": r.mandatory,
                "min_supported_version": r.min_supported_version,
                "release_notes": r.release_notes,
                "is_published": r.is_published,
                "published_at": r.published_at,
                "created_at": r.created_at,
            }
            for r in rows
        ]
    }


@router.post("/releases/presign-upload")
def presign_release_upload(
    body: PresignUploadRequest,
    ctx: AuthContext = Depends(require_admin),
    settings: Settings = Depends(get_settings),
):
    return presign_upload_url(settings, body.object_key, body.content_type)


@router.post("/releases", status_code=201)
def create_release(
    body: AdminReleaseCreateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    exists = db.scalar(
        select(AppRelease).where(
            AppRelease.version == body.version,
            AppRelease.channel == body.channel,
            AppRelease.platform == body.platform,
            AppRelease.arch == body.arch,
        )
    )
    if exists:
        raise ConflictError("Release already exists for this version/channel/platform/arch.")
    now = utcnow()
    rel = AppRelease(
        version=body.version,
        channel=body.channel,
        platform=body.platform,
        arch=body.arch,
        file_name=body.file_name,
        object_key=body.object_key,
        download_url=body.download_url,
        file_size=body.file_size,
        sha256=body.sha256.lower(),
        authenticode_signed=body.authenticode_signed,
        authenticode_thumbprint=body.authenticode_thumbprint,
        mandatory=body.mandatory,
        min_supported_version=body.min_supported_version,
        release_notes=body.release_notes,
        is_published=body.is_published,
        created_by=ctx.user.id,
        published_at=now if body.is_published else None,
    )
    db.add(rel)
    log_audit(
        db,
        action="admin.release_created",
        actor=ctx.user,
        target_type="app_release",
        target_id=f"{body.version}:{body.channel}",
        ip_address=ctx.ip_address,
        after={"version": body.version, "channel": body.channel, "sha256": rel.sha256, "published": body.is_published},
    )
    db.commit()
    return {"ok": True, "id": rel.id, "version": rel.version}


@router.patch("/releases/{release_id}")
def update_release(
    release_id: str,
    body: AdminReleaseUpdateRequest,
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    rel = db.get(AppRelease, release_id)
    if not rel:
        raise NotFoundError("Release not found.")
    updates = body.model_dump(exclude_none=True)
    if updates.get("is_published") is True and rel.published_at is None:
        rel.published_at = utcnow()
    for k, v in updates.items():
        setattr(rel, k, v)
    log_audit(
        db,
        action="admin.release_updated",
        actor=ctx.user,
        target_type="app_release",
        target_id=rel.id,
        ip_address=ctx.ip_address,
        after=updates,
    )
    db.commit()
    return {"ok": True, "id": rel.id, "is_published": rel.is_published}


# ---- Audit logs ----

@router.get("/audit-logs")
def list_audit_logs(
    action: str = Query(default="", max_length=80),
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_admin),
    db: Session = Depends(get_db),
):
    stmt = select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit)
    if action.strip():
        stmt = stmt.where(AuditLog.action.like(f"%{action.strip()}%"))
    rows = db.scalars(stmt).all()
    return {
        "items": [
            {
                "id": a.id,
                "actor_email": a.actor_email,
                "actor_role": a.actor_role,
                "action": a.action,
                "target_type": a.target_type,
                "target_id": a.target_id,
                "ip_address": a.ip_address,
                "before_json": a.before_json,
                "after_json": a.after_json,
                "created_at": a.created_at,
            }
            for a in rows
        ]
    }
