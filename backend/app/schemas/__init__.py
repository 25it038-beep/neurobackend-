"""Pydantic v2 strict request/response schemas."""
from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _normalize_email(v: str) -> str:
    s = v.strip().lower()
    if "@" not in s or "." not in s.split("@")[-1] or len(s) < 5 or " " in s:
        raise ValueError("Enter a valid email address.")
    return s


# ---- Auth ----

class DeviceInfo(StrictModel):
    fingerprint: Optional[str] = Field(default=None, max_length=256)
    name: Optional[str] = Field(default="NEURO Desktop", max_length=120)
    platform: str = Field(default="win32", max_length=32)
    arch: str = Field(default="x64", max_length=24)
    app_version: str = Field(default="2.0.0", max_length=32)


class RegisterRequest(StrictModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=120)
    device: Optional[DeviceInfo] = None

    @field_validator("email")
    @classmethod
    def _val_email(cls, v: str) -> str:
        return _normalize_email(v)


class LoginRequest(StrictModel):
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=1, max_length=128)
    device: Optional[DeviceInfo] = None

    @field_validator("email")
    @classmethod
    def _val_email(cls, v: str) -> str:
        return _normalize_email(v)


class RefreshRequest(StrictModel):
    refresh_token: str = Field(min_length=16, max_length=512)


class ClerkExchangeRequest(StrictModel):
    clerk_token: str = Field(min_length=16, max_length=8192)
    device: Optional[DeviceInfo] = None


class LogoutRequest(StrictModel):
    refresh_token: Optional[str] = Field(default=None, max_length=512)
    revoke_all: bool = False


class ProfileUpdateRequest(StrictModel):
    full_name: str = Field(min_length=1, max_length=120)


# ---- AI Gateway ----

class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")
    role: Literal["system", "user", "assistant", "tool", "developer"]
    content: Any = None
    tool_calls: Optional[list[dict[str, Any]]] = None
    tool_call_id: Optional[str] = None
    name: Optional[str] = None


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: Optional[str] = Field(default=None, max_length=160)
    messages: list[ChatMessage] = Field(min_length=1, max_length=500)
    temperature: float = Field(default=0.4, ge=0.0, le=2.0)
    max_tokens: Optional[int] = Field(default=None, ge=1, le=65536)
    max_completion_tokens: Optional[int] = Field(default=None, ge=1, le=65536)
    stream: bool = False
    tools: Optional[list[dict[str, Any]]] = None
    tool_choice: Any = None
    request_id: Optional[str] = Field(default=None, max_length=80)


# ---- Billing ----

class CreateOrderRequest(StrictModel):
    kind: Literal["token_pack", "subscription"]
    code: str = Field(min_length=2, max_length=48)


class VerifyPaymentRequest(StrictModel):
    razorpay_order_id: str = Field(min_length=6, max_length=80)
    razorpay_payment_id: str = Field(min_length=6, max_length=80)
    razorpay_signature: str = Field(min_length=16, max_length=200)


# ---- Admin ----

class AdminUserUpdateRequest(StrictModel):
    status: Optional[Literal["active", "suspended"]] = None
    role: Optional[Literal["user", "support", "admin", "superadmin"]] = None


class AdminTokenAdjustRequest(StrictModel):
    user_id: str = Field(min_length=8, max_length=36)
    bucket: Literal["subscription", "purchased"]
    amount: int = Field(ge=-100_000_000, le=100_000_000)
    reason: str = Field(min_length=3, max_length=240)
    idempotency_key: Optional[str] = Field(default=None, max_length=120)

    @field_validator("amount")
    @classmethod
    def _nonzero_amount(cls, v: int) -> int:
        if v == 0:
            raise ValueError("Adjustment amount cannot be zero.")
        return v


class AdminProviderCreateRequest(StrictModel):
    slug: str = Field(min_length=2, max_length=48, pattern=r"^[a-z0-9-]+$")
    name: str = Field(min_length=2, max_length=100)
    provider_type: Literal["neuro", "nvidia", "openai", "openrouter", "deepseek", "anthropic", "custom"]
    base_url: str = Field(min_length=8, max_length=255)
    api_key: str = Field(default="", max_length=500)
    enabled: bool = True
    priority: int = Field(default=10, ge=1, le=1000)
    timeout_seconds: int = Field(default=120, ge=5, le=600)
    max_retries: int = Field(default=2, ge=0, le=5)


class AdminProviderUpdateRequest(StrictModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=100)
    base_url: Optional[str] = Field(default=None, min_length=8, max_length=255)
    api_key: Optional[str] = Field(default=None, max_length=500)
    enabled: Optional[bool] = None
    priority: Optional[int] = Field(default=None, ge=1, le=1000)
    timeout_seconds: Optional[int] = Field(default=None, ge=5, le=600)
    max_retries: Optional[int] = Field(default=None, ge=0, le=5)


class AdminModelCreateRequest(StrictModel):
    provider_id: str = Field(min_length=8, max_length=36)
    model_id: str = Field(min_length=2, max_length=160)
    upstream_model_id: str = Field(min_length=2, max_length=160)
    display_name: str = Field(min_length=2, max_length=120)
    tier: Literal["free", "pro", "ultra"] = "free"
    input_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    output_cost_per_1m_usd: float = Field(default=0.0, ge=0.0)
    input_token_multiplier: float = Field(default=1.0, gt=0.0, le=100.0)
    output_token_multiplier: float = Field(default=1.0, gt=0.0, le=100.0)
    context_window: int = Field(default=128000, ge=1024, le=2_000_000)
    supports_tools: bool = True
    supports_vision: bool = False
    supports_streaming: bool = True
    enabled: bool = True
    is_default: bool = False


class AdminModelUpdateRequest(StrictModel):
    display_name: Optional[str] = Field(default=None, min_length=2, max_length=120)
    tier: Optional[Literal["free", "pro", "ultra"]] = None
    input_cost_per_1m_usd: Optional[float] = Field(default=None, ge=0.0)
    output_cost_per_1m_usd: Optional[float] = Field(default=None, ge=0.0)
    input_token_multiplier: Optional[float] = Field(default=None, gt=0.0, le=100.0)
    output_token_multiplier: Optional[float] = Field(default=None, gt=0.0, le=100.0)
    context_window: Optional[int] = Field(default=None, ge=1024, le=2_000_000)
    supports_tools: Optional[bool] = None
    supports_vision: Optional[bool] = None
    supports_streaming: Optional[bool] = None
    enabled: Optional[bool] = None
    is_default: Optional[bool] = None


class AdminRateLimitUpdateRequest(StrictModel):
    requests_per_minute: int = Field(ge=1, le=100_000)
    tokens_per_minute: int = Field(ge=0, le=100_000_000)
    concurrent_requests: int = Field(ge=1, le=1000)
    description: Optional[str] = Field(default=None, max_length=255)


class AdminRefundRequest(StrictModel):
    amount_paise: Optional[int] = Field(default=None, ge=1)
    reason: str = Field(default="Admin refund", max_length=240)
    revoke_tokens: bool = True


class AdminReleaseCreateRequest(StrictModel):
    version: str = Field(min_length=5, max_length=32)
    channel: Literal["stable", "beta"] = "stable"
    platform: Literal["win32"] = "win32"
    arch: Literal["x64", "arm64"] = "x64"
    file_name: str = Field(min_length=5, max_length=180)
    object_key: str = Field(default="", max_length=255)
    download_url: str = Field(default="", max_length=500)
    file_size: int = Field(ge=0)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[a-fA-F0-9]{64}$")
    authenticode_signed: bool = False
    authenticode_thumbprint: Optional[str] = Field(default=None, max_length=80)
    mandatory: bool = False
    min_supported_version: Optional[str] = Field(default=None, max_length=32)
    release_notes: str = Field(default="", max_length=10000)
    is_published: bool = False


class AdminReleaseUpdateRequest(StrictModel):
    is_published: Optional[bool] = None
    mandatory: Optional[bool] = None
    min_supported_version: Optional[str] = Field(default=None, max_length=32)
    release_notes: Optional[str] = Field(default=None, max_length=10000)
    download_url: Optional[str] = Field(default=None, max_length=500)
    object_key: Optional[str] = Field(default=None, max_length=255)
    authenticode_signed: Optional[bool] = None
    authenticode_thumbprint: Optional[str] = Field(default=None, max_length=80)


class PresignUploadRequest(StrictModel):
    object_key: str = Field(min_length=3, max_length=255)
    content_type: str = Field(default="application/octet-stream", max_length=120)
