"""Atomic token wallet, reservation, settlement, refund, and ledger service.

Key guarantees:
- Separate subscription (expiring) and purchased (non-expiring by default) balances.
- Subscription balance is always reserved/consumed before purchased balance.
- Row-level locking (`SELECT ... FOR UPDATE`) prevents concurrent double spending.
- Unique idempotency keys on reservations and ledger entries prevent duplicates.
"""
from datetime import timedelta
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError, InsufficientTokensError
from app.db.base import ensure_utc, utcnow
from app.models.entities import Plan, Subscription, TokenLedgerEntry, TokenReservation, TokenWallet


def _lock_wallet(db: Session, user_id: str) -> TokenWallet:
    stmt = select(TokenWallet).where(TokenWallet.user_id == user_id)
    bind = db.get_bind()
    if bind is not None and bind.dialect.name != "sqlite":
        stmt = stmt.with_for_update()
    wallet = db.scalar(stmt)
    if wallet is None:
        wallet = TokenWallet(user_id=user_id, subscription_balance=0, purchased_balance=0)
        db.add(wallet)
        db.flush()
    _apply_expiry_locked(db, wallet)
    return wallet


def _apply_expiry_locked(db: Session, wallet: TokenWallet) -> None:
    now = utcnow()
    if (
        wallet.subscription_expires_at is not None
        and ensure_utc(wallet.subscription_expires_at) <= now
        and wallet.subscription_balance > 0
    ):
        expired_amount = max(0, int(wallet.subscription_balance) - int(wallet.reserved_subscription))
        if expired_amount > 0:
            wallet.subscription_balance -= expired_amount
            wallet.version += 1
            idem = f"expiry:sub:{wallet.user_id}:{int(ensure_utc(wallet.subscription_expires_at).timestamp())}"
            if not db.scalar(select(TokenLedgerEntry).where(TokenLedgerEntry.idempotency_key == idem)):
                db.add(
                    TokenLedgerEntry(
                        user_id=wallet.user_id,
                        bucket="subscription",
                        entry_type="expiry",
                        amount=-expired_amount,
                        balance_after=wallet.subscription_balance,
                        reference_type="expiry",
                        reference_id=wallet.user_id,
                        idempotency_key=idem,
                        description="Expired monthly subscription allowance",
                    )
                )
    if (
        wallet.purchased_expires_at is not None
        and ensure_utc(wallet.purchased_expires_at) <= now
        and wallet.purchased_balance > 0
    ):
        expired_amount = max(0, int(wallet.purchased_balance) - int(wallet.reserved_purchased))
        if expired_amount > 0:
            wallet.purchased_balance -= expired_amount
            wallet.version += 1
            idem = f"expiry:pur:{wallet.user_id}:{int(ensure_utc(wallet.purchased_expires_at).timestamp())}"
            if not db.scalar(select(TokenLedgerEntry).where(TokenLedgerEntry.idempotency_key == idem)):
                db.add(
                    TokenLedgerEntry(
                        user_id=wallet.user_id,
                        bucket="purchased",
                        entry_type="expiry",
                        amount=-expired_amount,
                        balance_after=wallet.purchased_balance,
                        reference_type="expiry",
                        reference_id=wallet.user_id,
                        idempotency_key=idem,
                        description="Expired purchased token balance",
                    )
                )


def get_wallet_snapshot(db: Session, user_id: str) -> dict:
    wallet = _lock_wallet(db, user_id)
    db.flush()
    return {
        "user_id": wallet.user_id,
        "subscription_balance": int(wallet.subscription_balance),
        "purchased_balance": int(wallet.purchased_balance),
        "reserved_subscription": int(wallet.reserved_subscription),
        "reserved_purchased": int(wallet.reserved_purchased),
        "available_subscription": wallet.available_subscription,
        "available_purchased": wallet.available_purchased,
        "available_total": wallet.available_total,
        "subscription_expires_at": wallet.subscription_expires_at,
        "purchased_expires_at": wallet.purchased_expires_at,
    }


def reserve_tokens(
    db: Session,
    *,
    user_id: str,
    request_id: str,
    amount: int,
    ttl_seconds: int = 300,
) -> TokenReservation:
    if amount <= 0:
        raise AppError("Reservation amount must be positive.")

    existing = db.scalar(select(TokenReservation).where(TokenReservation.request_id == request_id))
    if existing:
        return existing

    wallet = _lock_wallet(db, user_id)
    avail_sub = wallet.available_subscription
    avail_pur = wallet.available_purchased
    if avail_sub + avail_pur < amount:
        raise InsufficientTokensError(
            "Insufficient NEURO tokens. Upgrade your plan or purchase a token pack to continue.",
            details={
                "required": amount,
                "available_total": avail_sub + avail_pur,
                "available_subscription": avail_sub,
                "available_purchased": avail_pur,
            },
        )

    take_sub = min(avail_sub, amount)
    take_pur = amount - take_sub

    wallet.reserved_subscription += take_sub
    wallet.reserved_purchased += take_pur
    wallet.version += 1

    now = utcnow()
    res = TokenReservation(
        user_id=user_id,
        request_id=request_id,
        sub_reserved=take_sub,
        pur_reserved=take_pur,
        status="held",
        expires_at=now + timedelta(seconds=ttl_seconds),
        created_at=now,
    )
    db.add(res)
    db.flush()

    if take_sub > 0:
        db.add(
            TokenLedgerEntry(
                user_id=user_id,
                bucket="subscription",
                entry_type="reservation_hold",
                amount=-take_sub,
                balance_after=wallet.subscription_balance,
                reference_type="ai_request",
                reference_id=request_id,
                idempotency_key=f"res-hold:sub:{request_id}",
                description="Reserved subscription tokens for AI request",
            )
        )
    if take_pur > 0:
        db.add(
            TokenLedgerEntry(
                user_id=user_id,
                bucket="purchased",
                entry_type="reservation_hold",
                amount=-take_pur,
                balance_after=wallet.purchased_balance,
                reference_type="ai_request",
                reference_id=request_id,
                idempotency_key=f"res-hold:pur:{request_id}",
                description="Reserved purchased tokens for AI request",
            )
        )
    db.commit()
    return res


def settle_reservation(
    db: Session,
    *,
    reservation_id: str,
    actual_tokens: int,
    description: str = "AI inference usage",
) -> TokenReservation:
    res = db.get(TokenReservation, reservation_id)
    if not res:
        raise AppError("Token reservation not found.")
    if res.status == "settled":
        return res

    wallet = _lock_wallet(db, res.user_id)
    actual = max(0, int(actual_tokens))

    # Release previous holds first if still held
    if res.status == "held":
        wallet.reserved_subscription = max(0, wallet.reserved_subscription - res.sub_reserved)
        wallet.reserved_purchased = max(0, wallet.reserved_purchased - res.pur_reserved)

    # Deduct actual usage (subscription bucket first, then purchased)
    charge_sub = min(wallet.subscription_balance, actual)
    remaining = actual - charge_sub
    charge_pur = min(wallet.purchased_balance, remaining)

    wallet.subscription_balance -= charge_sub
    wallet.purchased_balance -= charge_pur
    wallet.version += 1

    res.sub_settled = charge_sub
    res.pur_settled = charge_pur
    res.status = "settled"
    res.settled_at = utcnow()

    if charge_sub > 0:
        db.add(
            TokenLedgerEntry(
                user_id=res.user_id,
                bucket="subscription",
                entry_type="consumption_settle",
                amount=-charge_sub,
                balance_after=wallet.subscription_balance,
                reference_type="ai_request",
                reference_id=res.request_id,
                idempotency_key=f"settle:sub:{res.request_id}",
                description=description,
            )
        )
    if charge_pur > 0:
        db.add(
            TokenLedgerEntry(
                user_id=res.user_id,
                bucket="purchased",
                entry_type="consumption_settle",
                amount=-charge_pur,
                balance_after=wallet.purchased_balance,
                reference_type="ai_request",
                reference_id=res.request_id,
                idempotency_key=f"settle:pur:{res.request_id}",
                description=description,
            )
        )
    refunded_hold = (res.sub_reserved + res.pur_reserved) - (charge_sub + charge_pur)
    if refunded_hold > 0:
        db.add(
            TokenLedgerEntry(
                user_id=res.user_id,
                bucket="subscription" if res.sub_reserved >= res.pur_reserved else "purchased",
                entry_type="reservation_release",
                amount=refunded_hold,
                balance_after=wallet.subscription_balance + wallet.purchased_balance,
                reference_type="ai_request",
                reference_id=res.request_id,
                idempotency_key=f"settle-release:{res.request_id}",
                description="Released unused token reservation",
            )
        )
    db.commit()
    return res


def release_reservation(db: Session, *, reservation_id: str, reason: str = "Request failed") -> Optional[TokenReservation]:
    res = db.get(TokenReservation, reservation_id)
    if not res or res.status != "held":
        return res
    wallet = _lock_wallet(db, res.user_id)
    wallet.reserved_subscription = max(0, wallet.reserved_subscription - res.sub_reserved)
    wallet.reserved_purchased = max(0, wallet.reserved_purchased - res.pur_reserved)
    wallet.version += 1
    res.status = "released"
    res.settled_at = utcnow()
    total_released = res.sub_reserved + res.pur_reserved
    if total_released > 0:
        db.add(
            TokenLedgerEntry(
                user_id=res.user_id,
                bucket="subscription" if res.sub_reserved > 0 else "purchased",
                entry_type="reservation_release",
                amount=total_released,
                balance_after=wallet.subscription_balance + wallet.purchased_balance,
                reference_type="ai_request",
                reference_id=res.request_id,
                idempotency_key=f"release:{res.request_id}",
                description=reason[:250],
            )
        )
    db.commit()
    return res


def credit_tokens(
    db: Session,
    *,
    user_id: str,
    bucket: str,
    amount: int,
    entry_type: str,
    idempotency_key: str,
    description: str,
    reference_type: Optional[str] = None,
    reference_id: Optional[str] = None,
    expires_at=None,
    commit: bool = True,
) -> TokenWallet:
    if bucket not in {"subscription", "purchased"}:
        raise AppError("Invalid token bucket.")
    existing = db.scalar(
        select(TokenLedgerEntry).where(TokenLedgerEntry.idempotency_key == idempotency_key)
    )
    wallet = _lock_wallet(db, user_id)
    if existing:
        return wallet

    if bucket == "subscription":
        new_bal = wallet.subscription_balance + int(amount)
        if new_bal < 0:
            raise AppError("Adjustment would result in a negative subscription balance.")
        wallet.subscription_balance = new_bal
        if expires_at is not None:
            wallet.subscription_expires_at = expires_at
        balance_after = new_bal
    else:
        new_bal = wallet.purchased_balance + int(amount)
        if new_bal < 0:
            raise AppError("Adjustment would result in a negative purchased balance.")
        wallet.purchased_balance = new_bal
        if expires_at is not None:
            wallet.purchased_expires_at = expires_at
        balance_after = new_bal

    wallet.version += 1
    db.add(
        TokenLedgerEntry(
            user_id=user_id,
            bucket=bucket,
            entry_type=entry_type,
            amount=int(amount),
            balance_after=balance_after,
            reference_type=reference_type,
            reference_id=reference_id,
            idempotency_key=idempotency_key,
            description=description[:255],
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return wallet


def expire_stale_reservations(db: Session) -> int:
    now = utcnow()
    stale = db.scalars(
        select(TokenReservation).where(
            TokenReservation.status == "held",
            TokenReservation.expires_at <= now,
        )
    ).all()
    count = 0
    for res in stale:
        wallet = _lock_wallet(db, res.user_id)
        wallet.reserved_subscription = max(0, wallet.reserved_subscription - res.sub_reserved)
        wallet.reserved_purchased = max(0, wallet.reserved_purchased - res.pur_reserved)
        wallet.version += 1
        res.status = "expired"
        res.settled_at = now
        idem = f"expire-res:{res.id}"
        if not db.scalar(select(TokenLedgerEntry).where(TokenLedgerEntry.idempotency_key == idem)):
            db.add(
                TokenLedgerEntry(
                    user_id=res.user_id,
                    bucket="subscription" if res.sub_reserved > 0 else "purchased",
                    entry_type="reservation_release",
                    amount=res.sub_reserved + res.pur_reserved,
                    balance_after=wallet.subscription_balance + wallet.purchased_balance,
                    reference_type="reservation_timeout",
                    reference_id=res.request_id,
                    idempotency_key=idem,
                    description="Auto-released expired reservation",
                )
            )
        count += 1
    if count:
        db.commit()
    return count


def renew_due_free_subscriptions(db: Session) -> int:
    """Renew expired free-tier monthly allowances automatically."""
    now = utcnow()
    free_plan = db.scalar(select(Plan).where(Plan.code == "free"))
    if not free_plan:
        return 0
    due_subs = db.scalars(
        select(Subscription).where(
            Subscription.plan_id == free_plan.id,
            Subscription.status == "active",
            Subscription.current_period_end <= now,
        )
    ).all()
    renewed = 0
    for sub in due_subs:
        wallet = _lock_wallet(db, sub.user_id)
        new_end = now + timedelta(days=30)
        sub.current_period_start = now
        sub.current_period_end = new_end
        wallet.subscription_balance = free_plan.monthly_token_allowance
        wallet.subscription_expires_at = new_end
        wallet.version += 1
        idem = f"free-renew:{sub.user_id}:{new_end.strftime('%Y-%m-%d')}"
        if not db.scalar(select(TokenLedgerEntry).where(TokenLedgerEntry.idempotency_key == idem)):
            db.add(
                TokenLedgerEntry(
                    user_id=sub.user_id,
                    bucket="subscription",
                    entry_type="renewal",
                    amount=free_plan.monthly_token_allowance,
                    balance_after=wallet.subscription_balance,
                    reference_type="subscription",
                    reference_id=sub.id,
                    idempotency_key=idem,
                    description="Monthly free allowance renewal",
                )
            )
        renewed += 1
    if renewed:
        db.commit()
    return renewed
