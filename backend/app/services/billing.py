"""Razorpay billing, order creation, signature verification, webhook & refund service.

Security invariants:
- Amounts and token counts are always read from PostgreSQL catalog (never client input).
- Checkout verification uses HMAC-SHA256(order_id|payment_id, RAZORPAY_KEY_SECRET) with constant-time compare.
- Webhooks verify raw body HMAC-SHA256 with RAZORPAY_WEBHOOK_SECRET.
- Processing is strictly idempotent (duplicate verifies/webhooks never double-credit).
"""
from datetime import timedelta
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, ForbiddenError, NotFoundError
from app.core.security import verify_hmac_sha256
from app.db.base import new_id, utcnow
from app.models.entities import Payment, Plan, Subscription, TokenPack, User, WebhookEvent
from app.services.audit import log_audit
from app.services.tokens import credit_tokens


def _rzp_auth(settings: Settings) -> tuple[str, str]:
    if not settings.razorpay_configured:
        raise AppError(
            "Razorpay billing is not configured on this server yet.",
            status_code=503,
            code="billing_not_configured",
        )
    return settings.razorpay_key_id, settings.razorpay_key_secret


async def create_order(
    db: Session,
    *,
    user: User,
    kind: str,
    code: str,
    settings: Settings,
    ip_address: Optional[str] = None,
) -> dict[str, Any]:
    if kind == "token_pack":
        pack = db.scalar(select(TokenPack).where(TokenPack.code == code, TokenPack.active.is_(True)))
        if not pack:
            raise NotFoundError("Token pack not found.")
        amount_paise = int(pack.price_inr_paise)
        currency = pack.currency
        meta = {"pack_name": pack.name, "tokens": int(pack.tokens)}
    elif kind == "subscription":
        plan = db.scalar(select(Plan).where(Plan.code == code, Plan.active.is_(True)))
        if not plan or plan.price_inr_paise <= 0:
            raise NotFoundError("Paid subscription plan not found.")
        amount_paise = int(plan.price_inr_paise)
        currency = plan.currency
        meta = {"plan_name": plan.name, "monthly_token_allowance": int(plan.monthly_token_allowance)}
    else:
        raise AppError("Invalid billing item kind.")

    auth = _rzp_auth(settings)
    receipt = f"neuro_{kind[:3]}_{new_id().replace('-', '')[:18]}"
    rzp_payload = {
        "amount": amount_paise,
        "currency": currency,
        "receipt": receipt,
        "notes": {
            "user_id": user.id,
            "kind": kind,
            "code": code,
            "mode": settings.razorpay_mode,
        },
    }
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{settings.razorpay_api_base.rstrip('/')}/orders",
            auth=auth,
            json=rzp_payload,
        )
    if resp.status_code >= 400:
        raise AppError(
            "Unable to create Razorpay order.",
            status_code=502,
            code="razorpay_order_failed",
        )
    order_data = resp.json()
    rzp_order_id = order_data["id"]

    payment = Payment(
        user_id=user.id,
        kind=kind,
        reference_code=code,
        razorpay_order_id=rzp_order_id,
        amount_paise=amount_paise,
        currency=currency,
        mode=settings.razorpay_mode,
        status="created",
        idempotency_key=f"order:{rzp_order_id}",
        metadata_json={**meta, "receipt": receipt},
    )
    db.add(payment)
    log_audit(
        db,
        action="billing.order_created",
        actor=user,
        target_type="payment",
        target_id=payment.id,
        ip_address=ip_address,
        after={"kind": kind, "code": code, "amount_paise": amount_paise, "order_id": rzp_order_id, "mode": settings.razorpay_mode},
    )
    db.commit()
    return {
        "payment_id": payment.id,
        "razorpay_order_id": rzp_order_id,
        "razorpay_key_id": settings.razorpay_key_id,
        "amount_paise": amount_paise,
        "currency": currency,
        "mode": settings.razorpay_mode,
        "kind": kind,
        "code": code,
        "prefill": {"email": user.email, "name": user.full_name},
    }


def fulfill_payment_idempotent(
    db: Session,
    *,
    payment: Payment,
    razorpay_payment_id: str,
    source: str,
) -> Payment:
    """Idempotently mark payment captured and grant tokens or activate subscription."""
    if payment.fulfilled_at is not None and payment.status in {"captured", "refunded", "partially_refunded"}:
        return payment

    now = utcnow()
    payment.razorpay_payment_id = razorpay_payment_id
    payment.status = "captured"
    payment.fulfilled_at = now

    if payment.kind == "token_pack":
        pack = db.scalar(select(TokenPack).where(TokenPack.code == payment.reference_code))
        tokens = int(pack.tokens) if pack else int(payment.metadata_json.get("tokens", 0))
        if tokens > 0:
            payment.tokens_granted = tokens
            credit_tokens(
                db,
                user_id=payment.user_id,
                bucket="purchased",
                amount=tokens,
                entry_type="purchase",
                idempotency_key=f"pay-fulfill:{payment.id}",
                description=f"Purchased token pack ({payment.reference_code})",
                reference_type="payment",
                reference_id=payment.id,
                commit=False,
            )
    elif payment.kind == "subscription":
        plan = db.scalar(select(Plan).where(Plan.code == payment.reference_code))
        if plan:
            period_end = now + timedelta(days=30)
            # Mark prior active internal subscriptions superseded
            old_subs = db.scalars(
                select(Subscription).where(
                    Subscription.user_id == payment.user_id,
                    Subscription.status == "active",
                )
            ).all()
            for os_sub in old_subs:
                os_sub.status = "superseded"
            sub = Subscription(
                user_id=payment.user_id,
                plan_id=plan.id,
                status="active",
                provider="razorpay",
                provider_subscription_id=payment.razorpay_subscription_id,
                current_period_start=now,
                current_period_end=period_end,
            )
            db.add(sub)
            db.flush()
            payment.tokens_granted = int(plan.monthly_token_allowance)
            credit_tokens(
                db,
                user_id=payment.user_id,
                bucket="subscription",
                amount=int(plan.monthly_token_allowance),
                entry_type="renewal",
                idempotency_key=f"sub-fulfill:{payment.id}",
                description=f"Activated {plan.name} subscription allowance",
                reference_type="subscription",
                reference_id=sub.id,
                expires_at=period_end,
                commit=False,
            )

    log_audit(
        db,
        action="billing.payment_fulfilled",
        actor_role="system",
        target_type="payment",
        target_id=payment.id,
        after={
            "source": source,
            "razorpay_payment_id": razorpay_payment_id,
            "tokens_granted": payment.tokens_granted,
            "kind": payment.kind,
            "code": payment.reference_code,
        },
    )
    db.commit()
    return payment


def verify_checkout_signature(
    db: Session,
    *,
    user: User,
    razorpay_order_id: str,
    razorpay_payment_id: str,
    razorpay_signature: str,
    settings: Settings,
) -> Payment:
    if not settings.razorpay_key_secret:
        raise AppError("Razorpay secret is not configured.", status_code=503, code="billing_not_configured")

    payment = db.scalar(select(Payment).where(Payment.razorpay_order_id == razorpay_order_id))
    if not payment:
        raise NotFoundError("Payment order not found.")
    if payment.user_id != user.id:
        raise ForbiddenError("Payment order does not belong to this account.")

    signed_payload = f"{razorpay_order_id}|{razorpay_payment_id}".encode("utf-8")
    if not verify_hmac_sha256(signed_payload, razorpay_signature, settings.razorpay_key_secret):
        log_audit(
            db,
            action="billing.signature_verification_failed",
            actor=user,
            target_type="payment",
            target_id=payment.id,
            after={"razorpay_order_id": razorpay_order_id, "razorpay_payment_id": razorpay_payment_id},
        )
        db.commit()
        raise AppError("Invalid payment signature.", status_code=400, code="invalid_signature")

    return fulfill_payment_idempotent(
        db,
        payment=payment,
        razorpay_payment_id=razorpay_payment_id,
        source="checkout_verify",
    )


def process_webhook_event(
    db: Session,
    *,
    raw_body: bytes,
    signature: str,
    event_id_header: Optional[str],
    payload: dict[str, Any],
    settings: Settings,
) -> dict[str, Any]:
    secret = settings.razorpay_webhook_secret
    if not secret:
        raise AppError("Webhook secret is not configured.", status_code=503, code="webhook_not_configured")

    sig_ok = verify_hmac_sha256(raw_body, signature or "", secret)
    event_type = str(payload.get("event") or "unknown")
    event_id = (
        (event_id_header or "").strip()
        or str(payload.get("id") or "")
        or f"{event_type}:{hash(raw_body)}"
    )[:120]

    existing = db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event_id))
    if existing:
        if not sig_ok:
            raise AppError("Invalid webhook signature.", status_code=400, code="invalid_webhook_signature")
        return {"status": "duplicate", "event_id": event_id}

    record = WebhookEvent(
        provider="razorpay",
        event_id=event_id,
        event_type=event_type,
        signature_valid=sig_ok,
        payload_json=payload if sig_ok else {"redacted": "invalid_signature"},
        status="received" if sig_ok else "failed",
        error_message=None if sig_ok else "Invalid X-Razorpay-Signature",
    )
    db.add(record)
    if not sig_ok:
        db.commit()
        raise AppError("Invalid webhook signature.", status_code=400, code="invalid_webhook_signature")

    try:
        entity = ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}
        if event_type in {"payment.captured", "order.paid"}:
            order_id = entity.get("order_id") or (((payload.get("payload") or {}).get("order") or {}).get("entity") or {}).get("id")
            payment_id = entity.get("id") or f"wh_{event_id}"
            if order_id:
                pay = db.scalar(select(Payment).where(Payment.razorpay_order_id == order_id))
                if pay:
                    fulfill_payment_idempotent(db, payment=pay, razorpay_payment_id=payment_id, source=f"webhook:{event_type}")
                    record.status = "processed"
                else:
                    record.status = "ignored"
            else:
                record.status = "ignored"
        elif event_type == "payment.failed":
            order_id = entity.get("order_id")
            if order_id:
                pay = db.scalar(select(Payment).where(Payment.razorpay_order_id == order_id))
                if pay and pay.status == "created":
                    pay.status = "failed"
            record.status = "processed"
        elif event_type == "refund.processed":
            refund_entity = ((payload.get("payload") or {}).get("refund") or {}).get("entity") or {}
            rzp_pay_id = refund_entity.get("payment_id")
            refund_amt = int(refund_entity.get("amount") or 0)
            if rzp_pay_id:
                pay = db.scalar(select(Payment).where(Payment.razorpay_payment_id == rzp_pay_id))
                if pay:
                    pay.refunded_paise = min(pay.amount_paise, pay.refunded_paise + refund_amt)
                    pay.status = "refunded" if pay.refunded_paise >= pay.amount_paise else "partially_refunded"
            record.status = "processed"
        else:
            record.status = "ignored"
        record.processed_at = utcnow()
        db.commit()
        return {"status": record.status, "event_id": event_id}
    except Exception as exc:
        record.status = "failed"
        record.error_message = str(exc)[:500]
        record.processed_at = utcnow()
        db.commit()
        raise


async def refund_payment(
    db: Session,
    *,
    payment: Payment,
    amount_paise: Optional[int],
    actor: User,
    settings: Settings,
    reason: str = "Admin refund",
    revoke_tokens: bool = False,
) -> Payment:
    if payment.status not in {"captured", "partially_refunded"}:
        raise AppError("Only captured payments can be refunded.")
    if not payment.razorpay_payment_id:
        raise AppError("Missing Razorpay payment ID.")

    remaining = int(payment.amount_paise) - int(payment.refunded_paise)
    refund_amt = int(amount_paise) if amount_paise is not None else remaining
    if refund_amt <= 0 or refund_amt > remaining:
        raise AppError(f"Refund amount must be between 1 and {remaining} paise.")

    auth = _rzp_auth(settings)
    async with httpx.AsyncClient(timeout=20.0) as client:
        resp = await client.post(
            f"{settings.razorpay_api_base.rstrip('/')}/payments/{payment.razorpay_payment_id}/refund",
            auth=auth,
            json={"amount": refund_amt, "notes": {"reason": reason[:200], "admin_id": actor.id}},
        )
    if resp.status_code >= 400:
        raise AppError("Razorpay refund request failed.", status_code=502, code="refund_failed")

    payment.refunded_paise += refund_amt
    payment.status = "refunded" if payment.refunded_paise >= payment.amount_paise else "partially_refunded"

    if revoke_tokens and payment.tokens_granted > 0 and payment.kind == "token_pack":
        ratio = refund_amt / max(1, int(payment.amount_paise))
        clawback = int(round(payment.tokens_granted * ratio))
        if clawback > 0:
            try:
                credit_tokens(
                    db,
                    user_id=payment.user_id,
                    bucket="purchased",
                    amount=-clawback,
                    entry_type="refund",
                    idempotency_key=f"refund:{payment.id}:{payment.refunded_paise}",
                    description=f"Refund clawback ({reason})",
                    reference_type="payment",
                    reference_id=payment.id,
                    commit=False,
                )
            except AppError:
                pass

    log_audit(
        db,
        action="billing.refund_processed",
        actor=actor,
        target_type="payment",
        target_id=payment.id,
        after={"refund_paise": refund_amt, "status": payment.status, "reason": reason},
    )
    db.commit()
    return payment
