"""Authentication routes: register, login, refresh rotation, logout."""
from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, client_ip, get_auth_context
from app.core.config import Settings, get_settings
from app.core.errors import RateLimitError
from app.core.rate_limit import get_rate_limiter
from app.db.session import get_db
from app.schemas import ClerkExchangeRequest, LoginRequest, LogoutRequest, RefreshRequest, RegisterRequest
from app.services.auth import login_user, logout_session, register_user, rotate_refresh_token
from app.services.clerk_auth import exchange_clerk_session
from app.services.tokens import get_wallet_snapshot

router = APIRouter(prefix="/auth", tags=["auth"])


def _check_auth_rl(request: Request, action: str, settings: Settings) -> None:
    ip = client_ip(request)
    ok, _, retry = get_rate_limiter().check_rpm(f"auth:{action}:{ip}", settings.auth_rpm_limit)
    if not ok:
        raise RateLimitError("Too many authentication attempts. Please try again shortly.", retry_after=retry)


def _user_summary(user, wallet: dict) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "full_name": user.full_name,
        "role": user.role,
        "status": user.status,
        "email_verified": user.email_verified,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "wallet": wallet,
    }


@router.get("/config")
def auth_config(settings: Settings = Depends(get_settings)):
    """Public auth provider configuration. Never exposes secret keys."""
    return {
        "primary_auth": "clerk" if settings.clerk_configured else "local",
        "local_auth_enabled": True,
        "clerk_enabled": settings.clerk_configured,
        "clerk_publishable_key": settings.clerk_publishable_key if settings.clerk_configured else None,
        "clerk_issuer": settings.clerk_issuer if settings.clerk_configured else None,
        "clerk_hosted_signin_url": f"{settings.public_api_url.rstrip('/')}/auth/clerk" if settings.clerk_configured else None,
    }


@router.post("/clerk/exchange")
async def clerk_exchange(
    body: ClerkExchangeRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _check_auth_rl(request, "clerk", settings)
    dev = body.device
    user, tokens = await exchange_clerk_session(
        db,
        clerk_token=body.clerk_token,
        settings=settings,
        device_fingerprint=dev.fingerprint if dev else None,
        device_name=dev.name if dev else None,
        platform=dev.platform if dev else "win32",
        arch=dev.arch if dev else "x64",
        app_version=dev.app_version if dev else "2.0.0",
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:300],
    )
    return {"user": _user_summary(user, get_wallet_snapshot(db, user.id)), **tokens}


@router.post("/register", status_code=201)
def register(
    body: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _check_auth_rl(request, "register", settings)
    dev = body.device
    user, tokens = register_user(
        db,
        email=body.email,
        password=body.password,
        full_name=body.full_name,
        settings=settings,
        device_fingerprint=dev.fingerprint if dev else None,
        device_name=dev.name if dev else None,
        platform=dev.platform if dev else "win32",
        arch=dev.arch if dev else "x64",
        app_version=dev.app_version if dev else "2.0.0",
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:300],
    )
    return {"user": _user_summary(user, get_wallet_snapshot(db, user.id)), **tokens}


@router.post("/login")
def login(
    body: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _check_auth_rl(request, "login", settings)
    dev = body.device
    user, tokens = login_user(
        db,
        email=body.email,
        password=body.password,
        settings=settings,
        device_fingerprint=dev.fingerprint if dev else None,
        device_name=dev.name if dev else None,
        platform=dev.platform if dev else "win32",
        arch=dev.arch if dev else "x64",
        app_version=dev.app_version if dev else "2.0.0",
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:300],
    )
    return {"user": _user_summary(user, get_wallet_snapshot(db, user.id)), **tokens}


@router.post("/refresh")
def refresh(
    body: RefreshRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _check_auth_rl(request, "refresh", settings)
    user, tokens = rotate_refresh_token(
        db,
        raw_refresh_token=body.refresh_token,
        settings=settings,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent", "")[:300],
    )
    return {"user": _user_summary(user, get_wallet_snapshot(db, user.id)), **tokens}


@router.post("/logout")
def logout(
    body: LogoutRequest,
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    revoked = logout_session(
        db,
        raw_refresh_token=body.refresh_token,
        user=ctx.user,
        revoke_all_devices=body.revoke_all,
        ip_address=client_ip(request),
    )
    return {"ok": True, "revoked_sessions": revoked}
