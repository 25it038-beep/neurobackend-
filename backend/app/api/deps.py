"""FastAPI dependencies for authentication, RBAC, and request metadata."""
from dataclasses import dataclass
from typing import Optional

import jwt
from fastapi import Depends, Header, Request
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.errors import AuthError, ForbiddenError
from app.core.security import decode_access_token
from app.db.session import get_db
from app.models.entities import Device, User


@dataclass
class AuthContext:
    user: User
    device_id: Optional[str]
    ip_address: str
    user_agent: str


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return (request.client.host if request.client else "unknown")[:64]


async def get_auth_context(
    request: Request,
    authorization: Optional[str] = Header(default=None),
    x_device_fingerprint: Optional[str] = Header(default=None, alias="X-Device-Fingerprint"),
    x_device_name: Optional[str] = Header(default=None, alias="X-Device-Name"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthContext:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("Missing bearer token.")
    token = authorization[7:].strip()
    ip = client_ip(request)
    ua = request.headers.get("user-agent", "")[:300]

    # 1. Accept Clerk RS256 session tokens directly (no custom JWT required!)
    if settings.clerk_configured:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as exc:
            raise AuthError("Invalid access token.", code="invalid_token") from exc
        if header.get("alg") == "RS256":
            from app.services.clerk_auth import get_or_provision_clerk_user

            user, device_id, _ = await get_or_provision_clerk_user(
                db,
                clerk_token=token,
                settings=settings,
                device_fingerprint=x_device_fingerprint,
                device_name=x_device_name or "NEURO Desktop",
                ip_address=ip,
                user_agent=ua,
            )
            return AuthContext(user=user, device_id=device_id, ip_address=ip, user_agent=ua)

    # 2. Admin Control Center / legacy internal JWT verification
    try:
        payload = decode_access_token(token, settings)
    except jwt.ExpiredSignatureError as exc:
        raise AuthError("Access token expired.", code="token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise AuthError("Invalid access token.", code="invalid_token") from exc

    user_id = payload.get("sub")
    user = db.get(User, user_id)
    if not user:
        raise AuthError("User not found.", code="user_not_found")
    if user.status != "active":
        raise ForbiddenError("Account is suspended.", code="account_suspended")

    device_id = payload.get("did")
    if device_id:
        device = db.get(Device, device_id)
        if not device or device.user_id != user.id or device.revoked_at is not None:
            raise AuthError("Device session has been revoked.", code="device_revoked")

    return AuthContext(user=user, device_id=device_id, ip_address=ip, user_agent=ua)


def require_roles(*roles: str):
    allowed = set(roles)

    def _checker(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
        if ctx.user.role not in allowed:
            raise ForbiddenError("Administrative privileges required.")
        return ctx

    return _checker


require_admin = require_roles("admin", "superadmin")
require_superadmin = require_roles("superadmin")
