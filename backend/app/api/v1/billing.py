"""Billing & Razorpay endpoints (catalog, order creation, signature verification, history, webhooks)."""
import json
from typing import Optional

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context
from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.db.session import get_db
from app.models.entities import Payment, Plan, TokenPack
from app.schemas import CreateOrderRequest, VerifyPaymentRequest
from app.services.billing import create_order, process_webhook_event, verify_checkout_signature
from app.services.tokens import get_wallet_snapshot

router = APIRouter(prefix="/billing", tags=["billing"])
webhook_router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.get("/catalog")
def get_catalog(db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    plans = db.scalars(select(Plan).where(Plan.active.is_(True)).order_by(Plan.sort_order.asc())).all()
    packs = db.scalars(select(TokenPack).where(TokenPack.active.is_(True)).order_by(TokenPack.sort_order.asc())).all()
    return {
        "mode": settings.razorpay_mode,
        "razorpay_configured": settings.razorpay_configured,
        "razorpay_key_id": settings.razorpay_key_id if settings.razorpay_configured else None,
        "plans": [
            {
                "code": p.code,
                "name": p.name,
                "description": p.description,
                "price_inr_paise": int(p.price_inr_paise),
                "currency": p.currency,
                "billing_period": p.billing_period,
                "monthly_token_allowance": int(p.monthly_token_allowance),
                "max_devices": p.max_devices,
                "rpm_limit": p.rpm_limit,
                "tpm_limit": p.tpm_limit,
                "allowed_tiers": p.allowed_tiers,
                "features": p.features,
            }
            for p in plans
        ],
        "token_packs": [
            {
                "code": pk.code,
                "name": pk.name,
                "description": pk.description,
                "tokens": int(pk.tokens),
                "price_inr_paise": int(pk.price_inr_paise),
                "currency": pk.currency,
            }
            for pk in packs
        ],
    }


@router.post("/orders")
async def create_billing_order(
    body: CreateOrderRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    return await create_order(
        db,
        user=ctx.user,
        kind=body.kind,
        code=body.code,
        settings=settings,
        ip_address=ctx.ip_address,
    )


@router.post("/verify")
def verify_payment(
    body: VerifyPaymentRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    payment = verify_checkout_signature(
        db,
        user=ctx.user,
        razorpay_order_id=body.razorpay_order_id,
        razorpay_payment_id=body.razorpay_payment_id,
        razorpay_signature=body.razorpay_signature,
        settings=settings,
    )
    return {
        "ok": True,
        "payment": {
            "id": payment.id,
            "kind": payment.kind,
            "reference_code": payment.reference_code,
            "status": payment.status,
            "amount_paise": int(payment.amount_paise),
            "tokens_granted": int(payment.tokens_granted),
            "fulfilled_at": payment.fulfilled_at,
        },
        "wallet": get_wallet_snapshot(db, ctx.user.id),
    }


@router.get("/payments")
def list_my_payments(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(Payment)
        .where(Payment.user_id == ctx.user.id)
        .order_by(Payment.created_at.desc())
        .limit(limit)
    ).all()
    return {
        "items": [
            {
                "id": p.id,
                "kind": p.kind,
                "reference_code": p.reference_code,
                "razorpay_order_id": p.razorpay_order_id,
                "razorpay_payment_id": p.razorpay_payment_id,
                "amount_paise": int(p.amount_paise),
                "currency": p.currency,
                "mode": p.mode,
                "status": p.status,
                "refunded_paise": int(p.refunded_paise),
                "tokens_granted": int(p.tokens_granted),
                "fulfilled_at": p.fulfilled_at,
                "created_at": p.created_at,
            }
            for p in rows
        ]
    }


@webhook_router.post("/razorpay")
async def razorpay_webhook(
    request: Request,
    x_razorpay_signature: str = Header(default="", alias="X-Razorpay-Signature"),
    x_razorpay_event_id: Optional[str] = Header(default=None, alias="X-Razorpay-Event-Id"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as exc:
        raise AppError("Invalid JSON webhook body.", status_code=400, code="invalid_json") from exc
    return process_webhook_event(
        db,
        raw_body=raw_body,
        signature=x_razorpay_signature,
        event_id_header=x_razorpay_event_id,
        payload=payload,
        settings=settings,
    )
