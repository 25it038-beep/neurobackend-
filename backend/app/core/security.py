"""Cryptographic primitives: Argon2id, JWT, refresh tokens, Fernet secret vault, HMAC."""
import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings, get_settings

# OWASP-aligned Argon2id parameters
_ph = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=4,
    hash_len=32,
    salt_len=16,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, Exception):
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(password_hash)
    except Exception:
        return False


def generate_opaque_token(nbytes: int = 48) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    user_id: str,
    email: str,
    role: str,
    device_id: Optional[str] = None,
    settings: Optional[Settings] = None,
) -> tuple[str, int]:
    cfg = settings or get_settings()
    now = utcnow()
    expires_in = cfg.access_token_minutes * 60
    exp = now + timedelta(seconds=expires_in)
    payload: Dict[str, Any] = {
        "sub": user_id,
        "email": email,
        "role": role,
        "type": "access",
        "jti": secrets.token_hex(12),
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
        "iss": "neuro-cloud",
    }
    if device_id:
        payload["did"] = device_id
    token = jwt.encode(payload, cfg.jwt_secret, algorithm=cfg.jwt_algorithm)
    return token, expires_in


def decode_access_token(token: str, settings: Optional[Settings] = None) -> Dict[str, Any]:
    cfg = settings or get_settings()
    payload = jwt.decode(
        token,
        cfg.jwt_secret,
        algorithms=[cfg.jwt_algorithm],
        issuer="neuro-cloud",
        options={"require": ["sub", "exp", "iat", "type"]},
    )
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("Not an access token")
    return payload


def _fernet_instance(settings: Optional[Settings] = None) -> Fernet:
    cfg = settings or get_settings()
    raw = cfg.encryption_key.strip()
    if raw:
        key = raw.encode("utf-8")
    else:
        if cfg.is_production:
            raise RuntimeError("ENCRYPTION_KEY is required in production.")
        # Deterministic dev-only derivation from jwt_secret so restarts keep local secrets readable.
        digest = hashlib.sha256(f"neuro-dev-fernet:{cfg.jwt_secret}".encode("utf-8")).digest()
        key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_secret(plaintext: str, settings: Optional[Settings] = None) -> str:
    if not plaintext:
        return ""
    f = _fernet_instance(settings)
    return f.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str, settings: Optional[Settings] = None) -> str:
    if not ciphertext:
        return ""
    f = _fernet_instance(settings)
    try:
        return f.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise RuntimeError("Failed to decrypt stored provider secret.") from exc


def mask_secret(secret: str) -> str:
    s = (secret or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:4]}...{s[-4:]}"


def verify_hmac_sha256(message: bytes, signature: str, secret: str) -> bool:
    if not secret or not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())
