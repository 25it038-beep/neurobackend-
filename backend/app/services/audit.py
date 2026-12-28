"""Append-only audit logging helper."""
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.models.entities import AuditLog, User

SENSITIVE_KEYS = {
    "password",
    "password_hash",
    "api_key",
    "api_key_encrypted",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "authorization",
    "signature",
}


def _sanitize(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: "[REDACTED]" if k.lower() in SENSITIVE_KEYS else _sanitize(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


def log_audit(
    db: Session,
    *,
    action: str,
    actor: Optional[User] = None,
    actor_email: Optional[str] = None,
    actor_role: Optional[str] = None,
    target_type: Optional[str] = None,
    target_id: Optional[str] = None,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
    request_id: Optional[str] = None,
    before: Optional[dict[str, Any]] = None,
    after: Optional[dict[str, Any]] = None,
) -> AuditLog:
    entry = AuditLog(
        actor_user_id=actor.id if actor else None,
        actor_email=(actor.email if actor else actor_email),
        actor_role=(actor.role if actor else actor_role),
        action=action,
        target_type=target_type,
        target_id=target_id,
        ip_address=(ip_address or "")[:64] or None,
        user_agent=(user_agent or "")[:300] or None,
        request_id=(request_id or "")[:80] or None,
        before_json=_sanitize(before) if before is not None else None,
        after_json=_sanitize(after) if after is not None else None,
    )
    db.add(entry)
    return entry
