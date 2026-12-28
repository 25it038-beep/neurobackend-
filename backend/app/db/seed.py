"""Idempotent catalog seeding (plans, token packs, rate limits, optional bootstrap admin/provider).

NOTE: Does NOT fabricate fake users, payments, or metrics.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.logging import get_logger
from app.core.security import encrypt_secret, hash_password, mask_secret
from app.db.base import utcnow
from app.models.entities import (
    AIModel,
    AIProvider,
    Plan,
    RateLimitConfig,
    Subscription,
    TokenPack,
    TokenWallet,
    User,
)
from datetime import timedelta

logger = get_logger("neuro.seed")


DEFAULT_PLANS = [
    {
        "code": "free",
        "name": "Free",
        "description": "Essential NEURO Cloud access with a monthly starter token allowance and unlimited local GGUF inference.",
        "price_inr_paise": 0,
        "monthly_token_allowance": 100_000,
        "max_devices": 2,
        "rpm_limit": 15,
        "tpm_limit": 60_000,
        "allowed_tiers": ["free"],
        "features": [
            "100K monthly cloud tokens",
            "Up to 2 desktop devices",
            "Standard cloud models",
            "Unlimited offline local GGUF models",
        ],
        "sort_order": 0,
    },
    {
        "code": "pro",
        "name": "Pro",
        "description": "High-capacity reasoning, coding, and vision models for daily power users.",
        "price_inr_paise": 49_900,  # INR 499.00/mo
        "monthly_token_allowance": 2_000_000,
        "max_devices": 5,
        "rpm_limit": 45,
        "tpm_limit": 200_000,
        "allowed_tiers": ["free", "pro"],
        "features": [
            "2M monthly cloud tokens",
            "Up to 5 desktop devices",
            "Pro reasoning, coding & vision models",
            "Priority AI gateway routing",
        ],
        "sort_order": 1,
    },
    {
        "code": "ultra",
        "name": "Ultra",
        "description": "Maximum token allowance, flagship models, and highest throughput for teams and automation.",
        "price_inr_paise": 149_900,  # INR 1,499.00/mo
        "monthly_token_allowance": 10_000_000,
        "max_devices": 15,
        "rpm_limit": 120,
        "tpm_limit": 600_000,
        "allowed_tiers": ["free", "pro", "ultra"],
        "features": [
            "10M monthly cloud tokens",
            "Up to 15 desktop devices",
            "All flagship Ultra models",
            "Highest RPM/TPM throughput",
        ],
        "sort_order": 2,
    },
]

DEFAULT_PACKS = [
    {
        "code": "pack_500k",
        "name": "Starter Top-Up",
        "description": "500,000 non-expiring purchased cloud tokens",
        "tokens": 500_000,
        "price_inr_paise": 14_900,  # INR 149
        "sort_order": 1,
    },
    {
        "code": "pack_2m",
        "name": "Power Pack",
        "description": "2,000,000 non-expiring purchased cloud tokens",
        "tokens": 2_000_000,
        "price_inr_paise": 49_900,  # INR 499
        "sort_order": 2,
    },
    {
        "code": "pack_10m",
        "name": "Studio Pack",
        "description": "10,000,000 non-expiring purchased cloud tokens",
        "tokens": 10_000_000,
        "price_inr_paise": 199_900,  # INR 1,999
        "sort_order": 3,
    },
]

DEFAULT_RATE_LIMITS = [
    ("global", 120, 1_000_000, 10, "Global default safety ceiling"),
    ("plan:free", 15, 60_000, 2, "Free tier per-user limit"),
    ("plan:pro", 45, 200_000, 4, "Pro tier per-user limit"),
    ("plan:ultra", 120, 600_000, 8, "Ultra tier per-user limit"),
    ("endpoint:auth", 20, 0, 10, "Auth endpoints per-IP rate limit"),
]

DEFAULT_NEURO_MODELS = [
    {
        "model_id": "qwen/qwen4-35b-a3b",
        "upstream_model_id": "qwen/qwen4-35b-a3b",
        "display_name": "Qwen 4 35B A3B",
        "tier": "free",
        "input_cost_per_1m_usd": 0.15,
        "output_cost_per_1m_usd": 0.60,
        "input_token_multiplier": 1.0,
        "output_token_multiplier": 1.5,
        "context_window": 128000,
        "supports_tools": True,
        "supports_vision": False,
        "is_default": True,
    },
    {
        "model_id": "nvidia/nemotron-3.5-bolt-e4b",
        "upstream_model_id": "nvidia/nemotron-3.5-bolt-e4b",
        "display_name": "Nemotron 3.5 Bolt E4B",
        "tier": "free",
        "input_cost_per_1m_usd": 0.05,
        "output_cost_per_1m_usd": 0.15,
        "input_token_multiplier": 0.5,
        "output_token_multiplier": 0.75,
        "context_window": 32768,
        "supports_tools": True,
        "supports_vision": False,
        "is_default": False,
    },
    {
        "model_id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "upstream_model_id": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        "display_name": "Nemotron 3 Nano Omni 30B Reasoning",
        "tier": "pro",
        "input_cost_per_1m_usd": 0.30,
        "output_cost_per_1m_usd": 0.90,
        "input_token_multiplier": 1.25,
        "output_token_multiplier": 2.0,
        "context_window": 128000,
        "supports_tools": True,
        "supports_vision": True,
        "is_default": False,
    },
    {
        "model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "upstream_model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "display_name": "Nemotron 3.5 Super VL 120B",
        "tier": "pro",
        "input_cost_per_1m_usd": 0.50,
        "output_cost_per_1m_usd": 1.50,
        "input_token_multiplier": 1.5,
        "output_token_multiplier": 2.5,
        "context_window": 128000,
        "supports_tools": True,
        "supports_vision": True,
        "is_default": False,
    },
    {
        "model_id": "nvidia/nemotron-3-ultra-550b-a55b",
        "upstream_model_id": "nvidia/nemotron-3-ultra-550b-a55b",
        "display_name": "Nemotron 3 Ultra 550B",
        "tier": "ultra",
        "input_cost_per_1m_usd": 1.50,
        "output_cost_per_1m_usd": 4.50,
        "input_token_multiplier": 2.5,
        "output_token_multiplier": 4.0,
        "context_window": 128000,
        "supports_tools": True,
        "supports_vision": False,
        "is_default": False,
    },
]


def seed_catalog(db: Session, settings: Settings) -> None:
    """Seed commercial catalog records idempotently. Never creates fake users/payments."""
    for pdata in DEFAULT_PLANS:
        existing = db.scalar(select(Plan).where(Plan.code == pdata["code"]))
        if existing is None:
            db.add(Plan(**pdata))

    for pack in DEFAULT_PACKS:
        existing = db.scalar(select(TokenPack).where(TokenPack.code == pack["code"]))
        if existing is None:
            db.add(TokenPack(**pack))

    for scope, rpm, tpm, conc, desc in DEFAULT_RATE_LIMITS:
        existing = db.scalar(select(RateLimitConfig).where(RateLimitConfig.scope == scope))
        if existing is None:
            db.add(
                RateLimitConfig(
                    scope=scope,
                    requests_per_minute=rpm,
                    tokens_per_minute=tpm,
                    concurrent_requests=conc,
                    description=desc,
                )
            )

    provider = db.scalar(select(AIProvider).where(AIProvider.slug == "neuro"))
    if provider is None:
        raw_key = settings.bootstrap_neuro_api_key.strip()
        provider = AIProvider(
            slug="neuro",
            name="NEURO",
            provider_type="neuro",
            base_url=settings.bootstrap_neuro_base_url.rstrip("/"),
            api_key_encrypted=encrypt_secret(raw_key, settings) if raw_key else "",
            api_key_hint=mask_secret(raw_key) if raw_key else "",
            enabled=bool(raw_key),
            priority=10,
            timeout_seconds=120,
            max_retries=2,
        )
        db.add(provider)
        db.flush()
    elif settings.bootstrap_neuro_api_key.strip() and not provider.api_key_encrypted:
        raw_key = settings.bootstrap_neuro_api_key.strip()
        provider.api_key_encrypted = encrypt_secret(raw_key, settings)
        provider.api_key_hint = mask_secret(raw_key)
        provider.enabled = True

    for mdata in DEFAULT_NEURO_MODELS:
        existing = db.scalar(select(AIModel).where(AIModel.model_id == mdata["model_id"]))
        if existing is None:
            db.add(AIModel(provider_id=provider.id, **mdata))

    # Optional explicit bootstrap superadmin via environment variables
    admin_email = settings.bootstrap_admin_email.strip().lower()
    admin_pw = settings.bootstrap_admin_password
    if admin_email and admin_pw:
        admin = db.scalar(select(User).where(User.email == admin_email))
        if admin is None:
            now = utcnow()
            admin = User(
                email=admin_email,
                password_hash=hash_password(admin_pw),
                full_name=settings.bootstrap_admin_name.strip() or "NEURO Super Admin",
                role="superadmin",
                status="active",
                email_verified=True,
            )
            db.add(admin)
            db.flush()
            ultra_plan = db.scalar(select(Plan).where(Plan.code == "ultra"))
            if ultra_plan:
                db.add(
                    Subscription(
                        user_id=admin.id,
                        plan_id=ultra_plan.id,
                        status="active",
                        provider="internal",
                        current_period_start=now,
                        current_period_end=now + timedelta(days=365),
                    )
                )
                db.add(
                    TokenWallet(
                        user_id=admin.id,
                        subscription_balance=ultra_plan.monthly_token_allowance,
                        purchased_balance=0,
                        subscription_expires_at=now + timedelta(days=365),
                    )
                )
            logger.info("Bootstrapped superadmin account from environment", extra={"extra_data": {"email": admin_email}})

    db.commit()
