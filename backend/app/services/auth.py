"""Authentication, device binding, and rotating refresh token service."""
from datetime import timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, AuthError, ConflictError, ForbiddenError
from app.core.security import (
    create_access_token,
    generate_opaque_token,
    hash_password,
    password_needs_rehash,
    sha256_hex,
    verify_password,
)
from app.db.base import ensure_utc, new_id, utcnow
from app.models.entities import Device, Plan, RefreshToken, Subscription, TokenLedgerEntry, TokenWallet, User
from app.services.audit import log_audit


def get_active_subscription(db: Session, user_id: str) -> tuple[Optional[Subscription], Optional[Plan]]:
    now = utcnow()
    sub = db.scalar(
        select(Subscription)
        .where(
            Subscription.user_id == user_id,
            Subscription.status.in_(["active", "past_due"]),
        )
        .order_by(Subscription.current_period_end.desc(), Subscription.created_at.desc())
    )
    if sub and ensure_utc(sub.current_period_end) >= now:
        plan = db.get(Plan, sub.plan_id)
        return sub, plan
    free_plan = db.scalar(select(Plan).where(Plan.code == "free"))
    return None, free_plan


def _upsert_device(
    db: Session,
    *,
    user: User,
    plan: Optional[Plan],
    device_fingerprint: Optional[str],
    device_name: Optional[str],
    platform: str = "win32",
    arch: str = "x64",
    app_version: str = "2.0.0",
    ip_address: Optional[str] = None,
) -> Optional[Device]:
    fp = (device_fingerprint or "").strip()
    if not fp:
        return None
    fp_hash = sha256_hex(fp)
    now = utcnow()
    existing = db.scalar(
        select(Device).where(Device.user_id == user.id, Device.device_fingerprint == fp_hash)
    )
    if existing:
        if existing.revoked_at is not None:
            # Allow explicit re-login on a previously revoked device while enforcing max_devices
            active_count = db.scalar(
                select(func.count(Device.id)).where(
                    Device.user_id == user.id, Device.revoked_at.is_(None)
                )
            ) or 0
            limit = 25 if user.role in {"admin", "superadmin"} else (plan.max_devices if plan else 2)
            if active_count >= limit:
                raise ForbiddenError(
                    f"Device limit reached ({limit} active devices on your plan). Revoke an old device to continue.",
                    code="device_limit_reached",
                )
            existing.revoked_at = None
        existing.name = (device_name or existing.name or "NEURO Desktop")[:120]
        existing.platform = (platform or "win32")[:32]
        existing.arch = (arch or "x64")[:24]
        existing.app_version = (app_version or "2.0.0")[:32]
        existing.last_ip = (ip_address or "")[:64] or None
        existing.last_seen_at = now
        return existing

    active_count = db.scalar(
        select(func.count(Device.id)).where(Device.user_id == user.id, Device.revoked_at.is_(None))
    ) or 0
    limit = 25 if user.role in {"admin", "superadmin"} else (plan.max_devices if plan else 2)
    if active_count >= limit:
        raise ForbiddenError(
            f"Device limit reached ({limit} active devices on your plan). Revoke an old device first.",
            code="device_limit_reached",
        )
    device = Device(
        user_id=user.id,
        device_fingerprint=fp_hash,
        name=(device_name or "NEURO Desktop")[:120],
        platform=(platform or "win32")[:32],
        arch=(arch or "x64")[:24],
        app_version=(app_version or "2.0.0")[:32],
        last_ip=(ip_address or "")[:64] or None,
        last_seen_at=now,
    )
    db.add(device)
    db.flush()
    return device


def _issue_session_tokens(
    db: Session,
    *,
    user: User,
    device: Optional[Device],
    settings: Settings,
    family_id: Optional[str] = None,
) -> dict:
    access_token, expires_in = create_access_token(
        user_id=user.id,
        email=user.email,
        role=user.role,
        device_id=device.id if device else None,
        settings=settings,
    )
    raw_refresh = generate_opaque_token(48)
    now = utcnow()
    refresh_row = RefreshToken(
        user_id=user.id,
        device_id=device.id if device else None,
        token_hash=sha256_hex(raw_refresh),
        family_id=family_id or new_id(),
        created_at=now,
        expires_at=now + timedelta(days=settings.refresh_token_days),
    )
    db.add(refresh_row)
    db.flush()
    return {
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "token_type": "bearer",
        "expires_in": expires_in,
        "device_id": device.id if device else None,
        "_refresh_row": refresh_row,
    }


def register_user(
    db: Session,
    *,
    email: str,
    password: str,
    full_name: str,
    settings: Settings,
    device_fingerprint: Optional[str] = None,
    device_name: Optional[str] = None,
    platform: str = "win32",
    arch: str = "x64",
    app_version: str = "2.0.0",
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[User, dict]:
    clean_email = email.strip().lower()
    if len(password) < 8:
        raise AppError("Password must be at least 8 characters long.", code="weak_password")
    existing = db.scalar(select(User).where(User.email == clean_email))
    if existing:
        raise ConflictError("An account with this email already exists.", code="email_exists")

    free_plan = db.scalar(select(Plan).where(Plan.code == "free"))
    allowance = free_plan.monthly_token_allowance if free_plan else settings.default_free_monthly_tokens
    now = utcnow()
    period_end = now + timedelta(days=30)

    user = User(
        email=clean_email,
        password_hash=hash_password(password),
        full_name=full_name.strip()[:120],
        role="user",
        status="active",
        last_login_at=now,
    )
    db.add(user)
    db.flush()

    if free_plan:
        db.add(
            Subscription(
                user_id=user.id,
                plan_id=free_plan.id,
                status="active",
                provider="internal",
                current_period_start=now,
                current_period_end=period_end,
            )
        )

    wallet = TokenWallet(
        user_id=user.id,
        subscription_balance=allowance,
        purchased_balance=0,
        subscription_expires_at=period_end,
    )
    db.add(wallet)
    db.add(
        TokenLedgerEntry(
            user_id=user.id,
            bucket="subscription",
            entry_type="grant",
            amount=allowance,
            balance_after=allowance,
            reference_type="registration",
            reference_id=user.id,
            idempotency_key=f"register-grant:{user.id}",
            description="Initial monthly free token allowance",
        )
    )

    device = _upsert_device(
        db,
        user=user,
        plan=free_plan,
        device_fingerprint=device_fingerprint,
        device_name=device_name,
        platform=platform,
        arch=arch,
        app_version=app_version,
        ip_address=ip_address,
    )
    tokens = _issue_session_tokens(db, user=user, device=device, settings=settings)
    tokens.pop("_refresh_row", None)

    log_audit(
        db,
        action="auth.register",
        actor=user,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        after={"email": user.email, "initial_tokens": allowance, "device_id": device.id if device else None},
    )
    db.commit()
    return user, tokens


def login_user(
    db: Session,
    *,
    email: str,
    password: str,
    settings: Settings,
    device_fingerprint: Optional[str] = None,
    device_name: Optional[str] = None,
    platform: str = "win32",
    arch: str = "x64",
    app_version: str = "2.0.0",
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[User, dict]:
    clean_email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == clean_email))
    if not user or not verify_password(password, user.password_hash):
        log_audit(
            db,
            action="auth.login_failed",
            actor_email=clean_email,
            target_type="user",
            ip_address=ip_address,
            user_agent=user_agent,
        )
        db.commit()
        raise AuthError("Invalid email or password.", code="invalid_credentials")

    if user.status != "active":
        raise ForbiddenError("This account has been suspended or disabled.", code="account_suspended")

    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)

    user.last_login_at = utcnow()
    _, plan = get_active_subscription(db, user.id)
    device = _upsert_device(
        db,
        user=user,
        plan=plan,
        device_fingerprint=device_fingerprint,
        device_name=device_name,
        platform=platform,
        arch=arch,
        app_version=app_version,
        ip_address=ip_address,
    )
    tokens = _issue_session_tokens(db, user=user, device=device, settings=settings)
    tokens.pop("_refresh_row", None)

    log_audit(
        db,
        action="auth.login",
        actor=user,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        after={"device_id": device.id if device else None},
    )
    db.commit()
    return user, tokens


def rotate_refresh_token(
    db: Session,
    *,
    raw_refresh_token: str,
    settings: Settings,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[User, dict]:
    token_hash = sha256_hex(raw_refresh_token.strip())
    existing = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
    if not existing:
        raise AuthError("Invalid refresh token.", code="invalid_refresh_token")

    now = utcnow()
    # Reuse detection: presenting an already rotated/revoked refresh token revokes the entire family!
    if existing.revoked_at is not None:
        family_tokens = db.scalars(
            select(RefreshToken).where(
                RefreshToken.family_id == existing.family_id,
                RefreshToken.revoked_at.is_(None),
            )
        ).all()
        for ft in family_tokens:
            ft.revoked_at = now
        log_audit(
            db,
            action="auth.refresh_reuse_detected",
            actor_role="system",
            target_type="refresh_family",
            target_id=existing.family_id,
            ip_address=ip_address,
            user_agent=user_agent,
            after={"revoked_count": len(family_tokens), "user_id": existing.user_id},
        )
        db.commit()
        raise AuthError("Refresh token reuse detected. Please sign in again.", code="token_reuse_detected")

    if ensure_utc(existing.expires_at) <= now:
        existing.revoked_at = now
        db.commit()
        raise AuthError("Refresh token expired. Please sign in again.", code="refresh_token_expired")

    user = db.get(User, existing.user_id)
    if not user or user.status != "active":
        existing.revoked_at = now
        db.commit()
        raise ForbiddenError("Account unavailable.", code="account_suspended")

    device = db.get(Device, existing.device_id) if existing.device_id else None
    if device and device.revoked_at is not None:
        existing.revoked_at = now
        db.commit()
        raise AuthError("This device has been revoked. Please sign in again.", code="device_revoked")
    if device:
        device.last_seen_at = now
        device.last_ip = (ip_address or device.last_ip or "")[:64] or None

    issued = _issue_session_tokens(
        db,
        user=user,
        device=device,
        settings=settings,
        family_id=existing.family_id,
    )
    new_row = issued.pop("_refresh_row")
    existing.revoked_at = now
    existing.replaced_by_id = new_row.id
    db.commit()
    return user, issued


def logout_session(
    db: Session,
    *,
    raw_refresh_token: Optional[str],
    user: Optional[User] = None,
    revoke_all_devices: bool = False,
    ip_address: Optional[str] = None,
) -> int:
    now = utcnow()
    count = 0
    if revoke_all_devices and user:
        rows = db.scalars(
            select(RefreshToken).where(
                RefreshToken.user_id == user.id, RefreshToken.revoked_at.is_(None)
            )
        ).all()
        for row in rows:
            row.revoked_at = now
            count += 1
    elif raw_refresh_token:
        token_hash = sha256_hex(raw_refresh_token.strip())
        row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
        if row and row.revoked_at is None:
            family_rows = db.scalars(
                select(RefreshToken).where(
                    RefreshToken.family_id == row.family_id, RefreshToken.revoked_at.is_(None)
                )
            ).all()
            for frow in family_rows:
                frow.revoked_at = now
                count += 1
    if user:
        log_audit(
            db,
            action="auth.logout",
            actor=user,
            target_type="user",
            target_id=user.id,
            ip_address=ip_address,
            after={"revoked_tokens": count, "revoke_all": revoke_all_devices},
        )
    db.commit()
    return count
