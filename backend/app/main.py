"""NEURO Cloud FastAPI application entrypoint."""
from contextlib import asynccontextmanager
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.v1 import account, admin, ai, auth, billing, updates
from app.core.config import Settings, get_settings, validate_production_settings
from app.core.errors import AppError
from app.core.logging import configure_logging, get_logger
from app.core.rate_limit import get_rate_limiter
from app.db.base import Base
from app.db.seed import seed_catalog
from app.db.session import get_engine, get_session_factory, init_db_engine
import app.models  # noqa: F401

logger = get_logger("neuro.api")


def create_app(settings: Settings | None = None, *, init_schema: bool = True) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.debug)
    validate_production_settings(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        engine = init_db_engine(cfg.normalized_database_url)
        if init_schema and cfg.normalized_database_url.startswith("sqlite"):
            Base.metadata.create_all(bind=engine)
        if init_schema:
            try:
                with get_session_factory()() as db:
                    seed_catalog(db, cfg)
            except Exception as exc:
                logger.warning("Startup seed skipped", extra={"extra_data": {"error": str(exc)}})
        logger.info("NEURO Cloud API started", extra={"extra_data": {"env": cfg.app_env, "version": cfg.app_version}})
        yield

    application = FastAPI(
        title=cfg.app_name,
        version=cfg.app_version,
        docs_url="/docs" if not cfg.is_production else None,
        redoc_url="/redoc" if not cfg.is_production else None,
        lifespan=lifespan,
    )

    if settings is not None:
        application.dependency_overrides[get_settings] = lambda: settings

    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
    )

    @application.middleware("http")
    async def security_headers_and_request_id(request: Request, call_next):
        req_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        response = await call_next(request)
        response.headers["X-Request-Id"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        if cfg.is_production:
            response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"
        return response

    @application.exception_handler(AppError)
    async def app_error_handler(_request: Request, exc: AppError):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
            headers=exc.headers,
        )

    @application.get("/healthz", tags=["ops"])
    def healthz():
        return {"status": "ok", "service": "neuro-cloud-api", "version": cfg.app_version}

    @application.get("/readyz", tags=["ops"])
    def readyz():
        db_ok = False
        try:
            with get_engine().connect() as conn:
                conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception:
            db_ok = False
        redis_status = get_rate_limiter().health()
        status_code = 200 if db_ok else 503
        return JSONResponse(
            status_code=status_code,
            content={
                "status": "ready" if db_ok else "degraded",
                "database": {"connected": db_ok},
                "redis": redis_status,
                "razorpay_mode": cfg.razorpay_mode,
                "razorpay_configured": cfg.razorpay_configured,
                "storage_configured": cfg.storage_configured,
            },
        )

    prefix = "/api/v1"
    application.include_router(auth.router, prefix=prefix)
    application.include_router(account.router, prefix=prefix)
    application.include_router(ai.router, prefix=prefix)
    application.include_router(billing.router, prefix=prefix)
    application.include_router(billing.webhook_router, prefix=prefix)
    application.include_router(updates.router, prefix=prefix)
    application.include_router(admin.router, prefix=prefix)

    return application


app = create_app()
