"""Clerk backend authentication verification and user sync service.

All Clerk secret keys remain strictly on the backend (Render env vars) — never in the desktop EXE.
"""
from datetime import timedelta
from typing import Any, Optional

import httpx
import jwt
from jwt import PyJWKClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, AuthError, ForbiddenError
from app.core.security import generate_opaque_token, hash_password
from app.db.base import utcnow
from app.models.entities import Plan, Subscription, TokenLedgerEntry, TokenWallet, User
from app.services.audit import log_audit
from app.services.auth import _issue_session_tokens, _upsert_device, get_active_subscription

_jwk_clients: dict[str, PyJWKClient] = {}


def _get_jwk_client(jwks_url: str) -> PyJWKClient:
    client = _jwk_clients.get(jwks_url)
    if client is None:
        client = PyJWKClient(jwks_url, cache_keys=True)
        _jwk_clients[jwks_url] = client
    return client


def verify_clerk_jwt(token: str, settings: Settings) -> dict[str, Any]:
    if not settings.clerk_configured:
        raise AppError("Clerk authentication is not configured on this server.", status_code=503, code="clerk_not_configured")
    jwks_url = settings.effective_clerk_jwks_url
    if not jwks_url:
        raise AppError("Clerk JWKS URL is not configured.", status_code=503, code="clerk_not_configured")
    try:
        signing_key = _get_jwk_client(jwks_url).get_signing_key_from_jwt(token)
        decode_kwargs: dict[str, Any] = {
            "algorithms": ["RS256"],
            "options": {"require": ["sub", "exp", "iat"]},
        }
        if settings.clerk_issuer.strip():
            decode_kwargs["issuer"] = settings.clerk_issuer.strip().rstrip("/")
        claims = jwt.decode(token, signing_key.key, **decode_kwargs)
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Clerk session token expired.", code="clerk_token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("Invalid Clerk session token.", code="invalid_clerk_token") from exc

    azp_allow = list(settings.clerk_azp_list)
    if azp_allow:
        # Always allow the backend's own hosted /auth/clerk origin
        pub = settings.public_api_url.strip().rstrip("/")
        if pub and pub not in azp_allow:
            azp_allow.append(pub)
        azp = str(claims.get("azp") or "").rstrip("/")
        if azp not in [a.rstrip("/") for a in azp_allow]:
            raise ForbiddenError("Clerk token origin is not authorized.", code="invalid_clerk_azp")
    return claims


async def fetch_clerk_user_profile(clerk_user_id: str, settings: Settings) -> dict[str, str]:
    """Fetch primary email & name from Clerk Backend API using server-side CLERK_SECRET_KEY."""
    if not settings.clerk_secret_key:
        raise AppError("CLERK_SECRET_KEY is missing on the server.", status_code=503, code="clerk_not_configured")
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(
            f"https://api.clerk.com/v1/users/{clerk_user_id}",
            headers={"Authorization": f"Bearer {settings.clerk_secret_key}"},
        )
    if resp.status_code >= 400:
        raise AuthError("Failed to verify Clerk user profile.", code="clerk_profile_failed")
    data = resp.json()
    emails = data.get("email_addresses") or []
    primary_id = data.get("primary_email_address_id")
    email = ""
    for item in emails:
        if item.get("id") == primary_id and item.get("email_address"):
            email = str(item["email_address"]).strip().lower()
            break
    if not email and emails and emails[0].get("email_address"):
        email = str(emails[0]["email_address"]).strip().lower()
    if not email:
        raise AuthError("Clerk account has no primary email address.", code="clerk_email_missing")
    first = str(data.get("first_name") or "").strip()
    last = str(data.get("last_name") or "").strip()
    full_name = f"{first} {last}".strip() or str(data.get("username") or "").strip()
    return {"email": email, "full_name": full_name[:120], "email_verified": True}


async def get_or_provision_clerk_user(
    db: Session,
    *,
    clerk_token: str,
    settings: Settings,
    device_fingerprint: Optional[str] = None,
    device_name: Optional[str] = None,
    platform: str = "win32",
    arch: str = "x64",
    app_version: str = "2.5.1",
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[User, Optional[str], str]:
    """Verify a Clerk RS256 session JWT and return (user, device_id, clerk_user_id), provisioning on first login."""
    claims = verify_clerk_jwt(clerk_token, settings)
    clerk_user_id = str(claims.get("sub") or "").strip()
    email = str(claims.get("email") or "").strip().lower()
    full_name = str(claims.get("name") or "").strip()[:120]
    email_verified = bool(claims.get("email_verified", False))

    if not email or not full_name:
        try:
            profile = await fetch_clerk_user_profile(clerk_user_id, settings)
            email = email or profile["email"]
            full_name = profile["full_name"] or full_name
            email_verified = bool(profile.get("email_verified", email_verified))
        except Exception:
            if not email:
                raise

    user = db.scalar(select(User).where(User.email == email))
    now = utcnow()
    if user is None:
        free_plan = db.scalar(select(Plan).where(Plan.code == "free"))
        allowance = free_plan.monthly_token_allowance if free_plan else settings.default_free_monthly_tokens
        period_end = now + timedelta(days=30)
        user = User(
            email=email,
            password_hash=hash_password(generate_opaque_token(32)),
            full_name=full_name,
            role="user",
            status="active",
            email_verified=email_verified,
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
        db.add(
            TokenWallet(
                user_id=user.id,
                subscription_balance=allowance,
                purchased_balance=0,
                subscription_expires_at=period_end,
            )
        )
        db.add(
            TokenLedgerEntry(
                user_id=user.id,
                bucket="subscription",
                entry_type="grant",
                amount=allowance,
                balance_after=allowance,
                reference_type="clerk_registration",
                reference_id=clerk_user_id,
                idempotency_key=f"clerk-grant:{user.id}",
                description="Initial monthly free token allowance (Clerk auth)",
            )
        )
        log_audit(
            db,
            action="auth.clerk_provisioned",
            actor=user,
            target_type="user",
            target_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            after={"clerk_user_id": clerk_user_id, "email": email},
        )
    else:
        if user.status != "active":
            raise ForbiddenError("This account has been suspended.", code="account_suspended")
        user.last_login_at = now
        if email_verified and not user.email_verified:
            user.email_verified = True
        if full_name and user.full_name != full_name:
            user.full_name = full_name

    device_id = None
    if device_fingerprint:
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
        device_id = device.id if device else None

    db.commit()
    return user, device_id, clerk_user_id


async def exchange_clerk_session(
    db: Session,
    *,
    clerk_token: str,
    settings: Settings,
    device_fingerprint: Optional[str] = None,
    device_name: Optional[str] = None,
    platform: str = "win32",
    arch: str = "x64",
    app_version: str = "2.0.0",
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> tuple[User, dict]:
    user, device_id, clerk_user_id = await get_or_provision_clerk_user(
        db,
        clerk_token=clerk_token,
        settings=settings,
        device_fingerprint=device_fingerprint,
        device_name=device_name,
        platform=platform,
        arch=arch,
        app_version=app_version,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    from app.models.entities import Device

    device = db.get(Device, device_id) if device_id else None
    tokens = _issue_session_tokens(db, user=user, device=device, settings=settings)
    tokens.pop("_refresh_row", None)

    log_audit(
        db,
        action="auth.clerk_exchange",
        actor=user,
        target_type="user",
        target_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        after={"clerk_user_id": clerk_user_id, "device_id": device_id},
    )
    db.commit()
    return user, tokens
