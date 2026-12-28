"""Environment-based configuration for NEURO Cloud."""
from functools import lru_cache
from typing import List

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "NEURO Cloud API"
    app_env: str = "development"
    app_version: str = "1.0.0"
    debug: bool = False

    database_url: str = "sqlite:///./neuro_cloud_dev.db"
    redis_url: str = ""

    jwt_secret: str = "dev-only-insecure-secret-change-me-in-production-32bytes"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    refresh_token_days: int = 30

    encryption_key: str = ""

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Razorpay billing (Test Mode by default)
    razorpay_mode: str = "test"
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    razorpay_api_base: str = "https://api.razorpay.com/v1"

    # Object storage (S3 / Cloudflare R2 / B2)
    storage_bucket: str = ""
    storage_region: str = "auto"
    storage_endpoint_url: str = ""
    storage_access_key_id: str = ""
    storage_secret_access_key: str = ""
    storage_public_base_url: str = ""
    storage_presign_seconds: int = 900

    # Optional bootstrap accounts/provider (default NEURO provider uses NVIDIA-compatible API endpoint & models)
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_admin_name: str = "NEURO Super Admin"
    bootstrap_neuro_api_key: str = ""
    bootstrap_neuro_base_url: str = "https://integrate.api.nvidia.com/v1"

    # Token policy
    reservation_ttl_seconds: int = 300
    min_token_reservation: int = 100
    default_free_monthly_tokens: int = 100_000
    max_output_tokens_cap: int = 8192

    # Security / URLs
    public_api_url: str = "http://localhost:8000"
    auth_rpm_limit: int = 20

    @field_validator("razorpay_mode")
    @classmethod
    def _validate_rzp_mode(cls, v: str) -> str:
        val = v.strip().lower()
        if val not in {"test", "live"}:
            raise ValueError("RAZORPAY_MODE must be 'test' or 'live'")
        return val

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @property
    def normalized_database_url(self) -> str:
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://") :]
        if url.startswith("postgresql://") and "+psycopg" not in url and "+asyncpg" not in url:
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url

    @property
    def cors_origin_list(self) -> List[str]:
        items = [o.strip() for o in self.cors_origins.split(",") if o.strip()]
        return items or ["http://localhost:5173"]

    @property
    def razorpay_configured(self) -> bool:
        return bool(self.razorpay_key_id and self.razorpay_key_secret)

    @property
    def storage_configured(self) -> bool:
        return bool(
            self.storage_bucket
            and self.storage_access_key_id
            and self.storage_secret_access_key
        )


def validate_production_settings(settings: Settings) -> None:
    """Fail fast in production when critical secrets are missing or weak."""
    if not settings.is_production:
        return
    if "dev-only-insecure" in settings.jwt_secret or len(settings.jwt_secret) < 32:
        raise RuntimeError("JWT_SECRET must be a strong random value (>= 32 chars) in production.")
    if not settings.encryption_key:
        raise RuntimeError("ENCRYPTION_KEY (Fernet key) must be set in production.")
    if settings.normalized_database_url.startswith("sqlite"):
        raise RuntimeError("DATABASE_URL must point to PostgreSQL in production.")
    if settings.razorpay_mode == "live" and settings.razorpay_key_id.startswith("rzp_test_"):
        raise RuntimeError("Refusing live billing mode with a Razorpay test key.")
    if settings.razorpay_mode == "test" and settings.razorpay_key_id.startswith("rzp_live_"):
        raise RuntimeError("Refusing test billing mode with a Razorpay live key.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
