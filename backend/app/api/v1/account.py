"""Account profile, subscription, wallet, usage history, and device management routes."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context
from app.core.errors import NotFoundError
from app.db.base import utcnow
from app.db.session import get_db
from app.models.entities import AIRequest, Device, RefreshToken, TokenLedgerEntry
from app.schemas import ProfileUpdateRequest
from app.services.audit import log_audit
from app.services.auth import get_active_subscription
from app.services.tokens import get_wallet_snapshot

router = APIRouter(prefix="/account", tags=["account"])


@router.get("/me")
def get_me(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    sub, plan = get_active_subscription(db, ctx.user.id)
    wallet = get_wallet_snapshot(db, ctx.user.id)
    db.commit()
    return {
        "user": {
            "id": ctx.user.id,
            "email": ctx.user.email,
            "full_name": ctx.user.full_name,
            "role": ctx.user.role,
            "status": ctx.user.status,
            "email_verified": ctx.user.email_verified,
            "created_at": ctx.user.created_at,
            "last_login_at": ctx.user.last_login_at,
        },
        "subscription": {
            "id": sub.id if sub else None,
            "status": sub.status if sub else "active",
            "plan_code": plan.code if plan else "free",
            "plan_name": plan.name if plan else "Free",
            "monthly_token_allowance": plan.monthly_token_allowance if plan else 0,
            "max_devices": plan.max_devices if plan else 2,
            "allowed_tiers": plan.allowed_tiers if plan else ["free"],
            "current_period_start": sub.current_period_start if sub else None,
            "current_period_end": sub.current_period_end if sub else None,
            "cancel_at_period_end": sub.cancel_at_period_end if sub else False,
        },
        "wallet": wallet,
        "current_device_id": ctx.device_id,
    }


@router.patch("/me")
def update_me(
    body: ProfileUpdateRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    before = {"full_name": ctx.user.full_name}
    ctx.user.full_name = body.full_name.strip()[:120]
    log_audit(
        db,
        action="account.profile_updated",
        actor=ctx.user,
        target_type="user",
        target_id=ctx.user.id,
        ip_address=ctx.ip_address,
        before=before,
        after={"full_name": ctx.user.full_name},
    )
    db.commit()
    return {"ok": True, "full_name": ctx.user.full_name}


@router.get("/wallet")
def get_wallet(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    snap = get_wallet_snapshot(db, ctx.user.id)
    db.commit()
    return snap


@router.get("/ledger")
def get_ledger(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(TokenLedgerEntry)
        .where(TokenLedgerEntry.user_id == ctx.user.id)
        .order_by(TokenLedgerEntry.created_at.desc())
        .offset(offset)
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "bucket": r.bucket,
                "entry_type": r.entry_type,
                "amount": int(r.amount),
                "balance_after": int(r.balance_after),
                "reference_type": r.reference_type,
                "reference_id": r.reference_id,
                "description": r.description,
                "created_at": r.created_at,
            }
            for r in rows
        ]
    }


@router.get("/usage")
def get_usage(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(AIRequest)
        .where(AIRequest.user_id == ctx.user.id)
        .order_by(AIRequest.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": r.id,
                "request_id": r.request_id,
                "model_id": r.model_id,
                "status": r.status,
                "stream": r.stream,
                "prompt_tokens": r.prompt_tokens,
                "completion_tokens": r.completion_tokens,
                "total_tokens": r.total_tokens,
                "neuro_tokens_charged": int(r.neuro_tokens_charged),
                "latency_ms": r.latency_ms,
                "error_code": r.error_code,
                "created_at": r.created_at,
            }
            for r in rows
        ]
    }


@router.get("/devices")
def list_devices(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Device)
        .where(Device.user_id == ctx.user.id)
        .order_by(Device.last_seen_at.desc())
    ).all()
    return {
        "items": [
            {
                "id": d.id,
                "name": d.name,
                "platform": d.platform,
                "arch": d.arch,
                "app_version": d.app_version,
                "last_ip": d.last_ip,
                "last_seen_at": d.last_seen_at,
                "created_at": d.created_at,
                "revoked": d.revoked_at is not None,
                "revoked_at": d.revoked_at,
                "is_current": d.id == ctx.device_id,
            }
            for d in rows
        ]
    }


@router.delete("/devices/{device_id}")
def revoke_device(
    device_id: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    device = db.get(Device, device_id)
    if not device or device.user_id != ctx.user.id:
        raise NotFoundError("Device not found.")
    now = utcnow()
    device.revoked_at = now
    # Also revoke all refresh tokens bound to this device
    tokens = db.scalars(
        select(RefreshToken).where(
            RefreshToken.device_id == device.id, RefreshToken.revoked_at.is_(None)
        )
    ).all()
    for t in tokens:
        t.revoked_at = now
    log_audit(
        db,
        action="device.revoked",
        actor=ctx.user,
        target_type="device",
        target_id=device.id,
        ip_address=ctx.ip_address,
        after={"name": device.name, "revoked_tokens": len(tokens)},
    )
    db.commit()
    return {"ok": True, "device_id": device.id}
