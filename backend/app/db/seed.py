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
        "description": "Generous OpenCode-style starter allowance for daily coding sessions, plus unlimited offline local GGUF inference.",
        "price_inr_paise": 0,
        "monthly_token_allowance": 10_000_000,
        "max_devices": 2,
        "rpm_limit": 30,
        "tpm_limit": 300_000,
        "allowed_tiers": ["free"],
        "features": [
            "10M monthly cloud tokens",
            "Up to 2 desktop devices",
            "Fast NEURO Cloud models",
            "Unlimited offline local GGUF models",
        ],
        "sort_order": 0,
    },
    {
        "code": "pro",
        "name": "Pro",
        "description": "OpenCode Go-style high-volume reasoning, coding, and vision models built for heavy daily agentic development.",
        "price_inr_paise": 49_900,  # INR 499.00/mo
        "monthly_token_allowance": 100_000_000,
        "max_devices": 5,
        "rpm_limit": 90,
        "tpm_limit": 1_000_000,
        "allowed_tiers": ["free", "pro"],
        "features": [
            "100M monthly cloud tokens",
            "Up to 5 desktop devices",
            "Pro reasoning, coding & vision models",
            "Priority AI gateway routing",
        ],
        "sort_order": 1,
    },
    {
        "code": "ultra",
        "name": "Ultra",
        "description": "4x Pro headroom with maximum token allowance, flagship 120B VL model, and highest throughput for heavy automation.",
        "price_inr_paise": 149_900,  # INR 1,499.00/mo
        "monthly_token_allowance": 400_000_000,
        "max_devices": 15,
        "rpm_limit": 200,
        "tpm_limit": 2_500_000,
        "allowed_tiers": ["free", "pro", "ultra"],
        "features": [
            "400M monthly cloud tokens",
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
        "name": "Starter Top-Up (10M)",
        "description": "10,000,000 non-expiring purchased cloud tokens",
        "tokens": 10_000_000,
        "price_inr_paise": 14_900,  # INR 149
        "sort_order": 1,
    },
    {
        "code": "pack_2m",
        "name": "Power Pack (50M)",
        "description": "50,000,000 non-expiring purchased cloud tokens",
        "tokens": 50_000_000,
        "price_inr_paise": 49_900,  # INR 499
        "sort_order": 2,
    },
    {
        "code": "pack_10m",
        "name": "Studio Pack (250M)",
        "description": "250,000,000 non-expiring purchased cloud tokens",
        "tokens": 250_000_000,
        "price_inr_paise": 199_900,  # INR 1,999
        "sort_order": 3,
    },
]

DEFAULT_RATE_LIMITS = [
    ("global", 200, 3_000_000, 16, "Global default safety ceiling"),
    ("plan:free", 30, 300_000, 4, "Free tier per-user limit"),
    ("plan:pro", 90, 1_000_000, 8, "Pro tier per-user limit"),
    ("plan:ultra", 200, 2_500_000, 15, "Ultra tier per-user limit"),
    ("endpoint:auth", 20, 0, 10, "Auth endpoints per-IP rate limit"),
]

DEFAULT_NEURO_MODELS = [
    {
        "model_id": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "upstream_model_id": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "display_name": "NEURO Lightning 30B (Default)",
        "tier": "free",
        "input_cost_per_1m_usd": 0.10,
        "output_cost_per_1m_usd": 0.30,
        "input_token_multiplier": 1.0,
        "output_token_multiplier": 1.25,
        "context_window": 131072,
        "supports_tools": True,
        "supports_vision": False,
        "is_default": True,
    },
    {
        "model_id": "thinkingmachines/inkling-2-mini",
        "upstream_model_id": "thinkingmachines/inkling-2-mini",
        "display_name": "NEURO Inkling 2 Mini (Fast)",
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
        "display_name": "NEURO Omni 30B Reasoning",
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
        "model_id": "poolside/laguna-xs-2.1",
        "upstream_model_id": "poolside/laguna-xs-2.1",
        "display_name": "NEURO Laguna XS 2.1 (Code)",
        "tier": "pro",
        "input_cost_per_1m_usd": 0.25,
        "output_cost_per_1m_usd": 0.75,
        "input_token_multiplier": 1.25,
        "output_token_multiplier": 1.75,
        "context_window": 131072,
        "supports_tools": True,
        "supports_vision": False,
        "is_default": False,
    },
    {
        "model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "upstream_model_id": "nvidia/nemotron-3.5-super-vl-120b-a12b",
        "display_name": "NEURO Super VL 120B (Ultra)",
        "tier": "ultra",
        "input_cost_per_1m_usd": 0.50,
        "output_cost_per_1m_usd": 1.50,
        "input_token_multiplier": 1.5,
        "output_token_multiplier": 2.5,
        "context_window": 128000,
        "supports_tools": True,
        "supports_vision": True,
        "is_default": False,
    },
]


def seed_catalog(db: Session, settings: Settings) -> None:
    """Seed commercial catalog records idempotently. Never creates fake users/payments."""
    for pdata in DEFAULT_PLANS:
        existing = db.scalar(select(Plan).where(Plan.code == pdata["code"]))
        if existing is None:
            db.add(Plan(**pdata))
        else:
            # Keep live catalog aligned when upgrading default allowances
            if existing.monthly_token_allowance < pdata["monthly_token_allowance"]:
                existing.monthly_token_allowance = pdata["monthly_token_allowance"]
                existing.rpm_limit = pdata["rpm_limit"]
                existing.tpm_limit = pdata["tpm_limit"]
                existing.description = pdata["description"]
                existing.features = pdata["features"]

    for pack in DEFAULT_PACKS:
        existing = db.scalar(select(TokenPack).where(TokenPack.code == pack["code"]))
        if existing is None:
            db.add(TokenPack(**pack))
        else:
            if existing.tokens < pack["tokens"]:
                existing.tokens = pack["tokens"]
                existing.name = pack["name"]
                existing.description = pack["description"]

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
        elif existing.requests_per_minute < rpm or existing.tokens_per_minute < tpm:
            existing.requests_per_minute = max(existing.requests_per_minute, rpm)
            existing.tokens_per_minute = max(existing.tokens_per_minute, tpm)
            existing.concurrent_requests = max(existing.concurrent_requests, conc)

    provider = db.scalar(select(AIProvider).where(AIProvider.slug == "neuro"))
    raw_key = settings.effective_neuro_api_key
    if provider is None:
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
    elif raw_key and not provider.api_key_encrypted:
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
