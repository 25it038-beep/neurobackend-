"""NEURO Cloud FastAPI application entrypoint."""
from contextlib import asynccontextmanager
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import text

from app.api.v1 import account, admin, ai, auth, billing, integrations, updates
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
        allow_origin_regex=r"^(null|file://.*|app://.*|oc://.*|oc-preview://.*|http://localhost(:\d+)?|http://127\.0\.0\.1(:\d+)?)$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "Accept",
            "X-Request-Id",
            "X-Device-Fingerprint",
            "X-Device-Name",
        ],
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

    @application.get("/auth/clerk", response_class=HTMLResponse, tags=["auth"])
    @application.get("/auth/clerk/{_rest:path}", response_class=HTMLResponse, tags=["auth"])
    @application.get("/sso-callback", response_class=HTMLResponse, tags=["auth"])
    def hosted_clerk_signin(_rest: str = ""):
        """Hosted Clerk sign-in page for NEURO Desktop with secure localhost loopback redirect."""
        if not cfg.clerk_configured:
            return HTMLResponse(
                "<html><body style='background:#050507;color:#fff;font-family:sans-serif;display:grid;place-items:center;height:100vh'><h2>Clerk authentication is not configured on this server.</h2></body></html>",
                status_code=503,
            )
        pk = cfg.clerk_publishable_key
        html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>Sign in — NEURO Cloud</title>
  <script async crossorigin="anonymous" data-clerk-publishable-key="{pk}" src="https://cdn.jsdelivr.net/npm/@clerk/clerk-js@6/dist/clerk.browser.js" type="text/javascript"></script>
  <script async crossorigin="anonymous" src="https://cdn.jsdelivr.net/npm/@clerk/ui@1/dist/ui.browser.js" type="text/javascript"></script>
  <style>
    body {{ margin:0; min-height:100vh; background:#050507; color:#f4f4f8; font-family:system-ui,-apple-system,sans-serif; display:grid; place-items:center; padding:24px; }}
    .wrap {{ width:100%; max-width:460px; display:flex; flex-direction:column; gap:16px; align-items:center; text-align:center; }}
    .card {{ width:100%; background:#0e1018; border:1px solid rgba(232,211,162,.28); border-radius:16px; padding:22px; box-sizing:border-box; }}
    textarea {{ width:100%; box-sizing:border-box; background:#151827; color:#e8d3a2; border:1px solid rgba(255,255,255,.14); border-radius:10px; padding:10px; font-family:monospace; font-size:11px; }}
    button {{ margin-top:10px; padding:10px 16px; border-radius:10px; border:0; background:#6366F1; color:#fff; font-weight:600; cursor:pointer; }}
    .muted {{ color:rgba(244,244,248,.62); font-size:13px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <h2 style="margin:0">NEURO <span style="color:#e8d3a2">Cloud</span></h2>
    <p class="muted" id="status">Loading secure Clerk sign-in…</p>
    <div id="clerk-mount"></div>
    <div class="card" id="token-box" style="display:none">
      <div id="welcome" style="font-size:15px;font-weight:600;margin-bottom:6px"></div>
      <p class="muted" id="token-help">Copy this Clerk session token and paste it into the NEURO desktop app:</p>
      <textarea id="tok" rows="5" readonly></textarea>
      <div><button id="copy-btn" type="button">Copy Token</button> <button id="reopen-btn" type="button" style="display:none;background:#e8d3a2;color:#111">Open NEURO</button> <button id="signout-btn" type="button" style="background:#26293d">Sign Out</button></div>
    </div>
  </div>
  <script>
    const LOOPBACK_RE = /^http:\\/\\/(127\\.0\\.0\\.1|localhost):([1-9]\\d{{3,4}})\\/callback$/;
    function getLoopbackParams() {{
      const q = new URLSearchParams(window.location.search);
      const redir = q.get("redirect_uri") || sessionStorage.getItem("nc_redir") || "";
      const state = q.get("state") || sessionStorage.getItem("nc_state") || "";
      if (q.get("redirect_uri") && LOOPBACK_RE.test(q.get("redirect_uri"))) {{
        sessionStorage.setItem("nc_redir", q.get("redirect_uri"));
        sessionStorage.setItem("nc_state", q.get("state") || "");
      }}
      return {{
        redirectUri: LOOPBACK_RE.test(redir) ? redir : "",
        state: state || "",
      }};
    }}
    window.addEventListener("load", async () => {{
      const {{ redirectUri, state }} = getLoopbackParams();
      const returnUrl = redirectUri
        ? "/auth/clerk?redirect_uri=" + encodeURIComponent(redirectUri) + "&state=" + encodeURIComponent(state)
        : "/auth/clerk";
      try {{
        const loadOpts = {{
          afterSignOutUrl: returnUrl,
          signInFallbackRedirectUrl: returnUrl,
          signUpFallbackRedirectUrl: returnUrl,
        }};
        if (window.__internal_ClerkUICtor) {{
          loadOpts.ui = {{ ClerkUI: window.__internal_ClerkUICtor }};
        }}
        await window.Clerk.load(loadOpts);
        const status = document.getElementById("status");
        if (!window.Clerk.user) {{
          status.textContent = "Sign in with Clerk to automatically unlock NEURO Desktop.";
          window.Clerk.mountSignIn(document.getElementById("clerk-mount"), {{
            fallbackRedirectUrl: returnUrl,
            signUpFallbackRedirectUrl: returnUrl,
          }});
          window.Clerk.addListener(({{ user }}) => {{
            if (user) window.location.replace(returnUrl);
          }});
          return;
        }}
        const name = window.Clerk.user.firstName || window.Clerk.user.fullName || window.Clerk.user.primaryEmailAddress?.emailAddress || "User";
        const token = await window.Clerk.session.getToken();
        if (redirectUri && token) {{
          sessionStorage.removeItem("nc_redir");
          sessionStorage.removeItem("nc_state");
          const target = redirectUri + "#token=" + encodeURIComponent(token) + "&state=" + encodeURIComponent(state);
          status.textContent = "Hi " + name + "! Redirecting back to NEURO Desktop…";
          const reopen = document.getElementById("reopen-btn");
          reopen.style.display = "inline-block";
          reopen.onclick = () => {{ window.location.href = target; }};
          document.getElementById("token-help").textContent = "If NEURO didn't unlock automatically, click Open NEURO or copy this token:";
          document.getElementById("welcome").textContent = "Welcome, " + name + "!";
          document.getElementById("tok").value = token;
          document.getElementById("token-box").style.display = "block";
          document.getElementById("copy-btn").onclick = async () => {{
            await navigator.clipboard.writeText(token);
            document.getElementById("copy-btn").textContent = "Copied!";
          }};
          document.getElementById("signout-btn").onclick = async () => {{
            await window.Clerk.signOut();
            window.location.replace(returnUrl);
          }};
          setTimeout(() => {{ window.location.replace(target); }}, 250);
          return;
        }}
        status.textContent = "Authenticated via Clerk. Your API keys and usage limits are managed on NEURO Cloud.";
        document.getElementById("welcome").textContent = "Hi " + name + " — ready to connect NEURO!";
        document.getElementById("tok").value = token || "";
        document.getElementById("token-box").style.display = "block";
        document.getElementById("copy-btn").onclick = async () => {{
          await navigator.clipboard.writeText(document.getElementById("tok").value);
          document.getElementById("copy-btn").textContent = "Copied!";
        }};
        document.getElementById("signout-btn").onclick = async () => {{
          await window.Clerk.signOut();
          window.location.replace("/auth/clerk");
        }};
      }} catch (e) {{
        document.getElementById("status").textContent = "Failed to load Clerk: " + e.message;
      }}
    }});
  </script>
</body>
</html>"""
        return HTMLResponse(html)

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
    application.include_router(integrations.router, prefix=prefix)
    application.include_router(admin.router, prefix=prefix)

    return application


app = create_app()
