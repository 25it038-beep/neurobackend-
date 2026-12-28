"""Standardized application exceptions."""
from typing import Any, Dict, Optional


class AppError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status_code: int = 400,
        code: str = "bad_request",
        details: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details or {}
        self.headers = headers or {}


class AuthError(AppError):
    def __init__(self, message: str = "Authentication required.", code: str = "unauthorized") -> None:
        super().__init__(message, status_code=401, code=code)


class ForbiddenError(AppError):
    def __init__(self, message: str = "Insufficient permissions.", code: str = "forbidden") -> None:
        super().__init__(message, status_code=403, code=code)


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found.", code: str = "not_found") -> None:
        super().__init__(message, status_code=404, code=code)


class ConflictError(AppError):
    def __init__(self, message: str = "Conflict.", code: str = "conflict") -> None:
        super().__init__(message, status_code=409, code=code)


class InsufficientTokensError(AppError):
    def __init__(self, message: str = "Insufficient token balance.", details: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(message, status_code=402, code="insufficient_tokens", details=details)


class RateLimitError(AppError):
    def __init__(self, message: str = "Rate limit exceeded.", retry_after: int = 60) -> None:
        super().__init__(
            message,
            status_code=429,
            code="rate_limit_exceeded",
            headers={"Retry-After": str(retry_after)},
            details={"retry_after": retry_after},
        )
