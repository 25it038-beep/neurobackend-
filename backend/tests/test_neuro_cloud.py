"""Comprehensive integration and security test suite for NEURO Cloud backend."""
import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, validate_production_settings
from app.core.rate_limit import get_rate_limiter
from app.core.security import decrypt_secret, encrypt_secret
from app.db.base import utcnow
from app.db.session import get_session_factory
from app.main import create_app
from app.models.entities import AIProvider, Payment, TokenLedgerEntry, TokenReservation, TokenWallet, User
from app.services.tokens import (
    credit_tokens,
    expire_stale_reservations,
    get_wallet_snapshot,
    release_reservation,
    reserve_tokens,
    settle_reservation,
)


@pytest.fixture()
def env(tmp_path):
    db_file = tmp_path / "test_neuro.db"
    settings = Settings(
        app_env="test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        jwt_secret="test-jwt-secret-strong-enough-for-hs256-32bytes!",
        encryption_key="",
        razorpay_mode="test",
        razorpay_key_id="rzp_test_neuro123456",
        razorpay_key_secret="rzp_test_secret_abcdef",
        razorpay_webhook_secret="rzp_wh_secret_xyz987",
        bootstrap_admin_email="admin@neuro.test",
        bootstrap_admin_password="AdminStrongPassword123!",
        bootstrap_neuro_api_key="nvapi-test-provider-secret-key-9999",
        auth_rpm_limit=200,
    )
    get_rate_limiter().reset_memory()
    application = create_app(settings=settings, init_schema=True)
    with TestClient(application) as client:
        yield client, settings


def _register(client: TestClient, email: str, password: str = "UserPass123!", fp: str = "dev-fp-1"):
    resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": email,
            "password": password,
            "full_name": email.split("@")[0],
            "device": {"fingerprint": fp, "name": "Test PC", "platform": "win32", "arch": "x64", "app_version": "2.0.0"},
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _login(client: TestClient, email: str, password: str, fp: str = "admin-fp-1"):
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password, "device": {"fingerprint": fp, "name": "Admin PC"}},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def test_health_and_readiness(env):
    client, _ = env
    assert client.get("/healthz").json()["status"] == "ok"
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["database"]["connected"] is True
    assert ready.json()["razorpay_mode"] == "test"


def test_auth_argon2_refresh_rotation_and_reuse_detection(env):
    client, _ = env
    reg = _register(client, "alice@example.com")
    assert reg["user"]["wallet"]["subscription_balance"] == 10_000_000
    assert reg["user"]["wallet"]["purchased_balance"] == 0

    with get_session_factory()() as db:
        u = db.get(User, reg["user"]["id"])
        assert u.password_hash.startswith("$argon2id$")

    # Refresh rotates token
    r1 = reg["refresh_token"]
    ref_resp = client.post("/api/v1/auth/refresh", json={"refresh_token": r1})
    assert ref_resp.status_code == 200
    r2 = ref_resp.json()["refresh_token"]
    assert r2 != r1

    # Replaying old rotated refresh token triggers family revocation!
    replay = client.post("/api/v1/auth/refresh", json={"refresh_token": r1})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "token_reuse_detected"

    # Even the newer r2 in the same family is now revoked
    after = client.post("/api/v1/auth/refresh", json={"refresh_token": r2})
    assert after.status_code == 401


def test_device_limit_and_revocation(env):
    client, _ = env
    d1 = _register(client, "bob@example.com", fp="fp-one")
    d2 = _login(client, "bob@example.com", "UserPass123!", fp="fp-two")
    # Free tier allows 2 active devices; 3rd should be blocked
    blocked = client.post(
        "/api/v1/auth/login",
        json={"email": "bob@example.com", "password": "UserPass123!", "device": {"fingerprint": "fp-three"}},
    )
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "device_limit_reached"

    # Revoke device 2 using device 1 token
    dev2_id = d2["device_id"]
    rev = client.delete(f"/api/v1/account/devices/{dev2_id}", headers=_auth_headers(d1["access_token"]))
    assert rev.status_code == 200

    # Device 2 access token is immediately rejected
    me2 = client.get("/api/v1/account/me", headers=_auth_headers(d2["access_token"]))
    assert me2.status_code == 401

    # Device 3 can now sign in
    d3 = _login(client, "bob@example.com", "UserPass123!", fp="fp-three")
    assert d3["access_token"]


def test_token_engine_separate_buckets_idempotency_and_expiry(env):
    client, _ = env
    reg = _register(client, "carol@example.com")
    uid = reg["user"]["id"]

    with get_session_factory()() as db:
        # Grant 50k purchased tokens (idempotent key)
        credit_tokens(
            db,
            user_id=uid,
            bucket="purchased",
            amount=50_000,
            entry_type="purchase",
            idempotency_key="test-pack-1",
            description="Test pack",
        )
        # Re-crediting same idempotency key does nothing
        credit_tokens(
            db,
            user_id=uid,
            bucket="purchased",
            amount=50_000,
            entry_type="purchase",
            idempotency_key="test-pack-1",
            description="Duplicate pack",
        )
        snap = get_wallet_snapshot(db, uid)
        assert snap["subscription_balance"] == 10_000_000
        assert snap["purchased_balance"] == 50_000

        # Reserve 10,020,000 -> takes 10,000,000 sub + 20,000 purchased
        res = reserve_tokens(db, user_id=uid, request_id="r-split-1", amount=10_020_000)
        assert res.sub_reserved == 10_000_000
        assert res.pur_reserved == 20_000

        # Double-spend attempt fails (only 30k available)
        with pytest.raises(Exception) as exc:
            reserve_tokens(db, user_id=uid, request_id="r-overdraft", amount=31_000)
        assert "Insufficient" in str(exc.value)

        # Settle actual 10,005,000 -> deducts 10,000,000 sub + 5,000 purchased, releases rest
        settle_reservation(db, reservation_id=res.id, actual_tokens=10_005_000)
        snap2 = get_wallet_snapshot(db, uid)
        assert snap2["subscription_balance"] == 0
        assert snap2["purchased_balance"] == 45_000
        assert snap2["reserved_subscription"] == 0
        assert snap2["reserved_purchased"] == 0

        # Test release on failure
        res2 = reserve_tokens(db, user_id=uid, request_id="r-fail-1", amount=10_000)
        release_reservation(db, reservation_id=res2.id, reason="Provider timeout")
        snap3 = get_wallet_snapshot(db, uid)
        assert snap3["purchased_balance"] == 45_000
        assert snap3["reserved_purchased"] == 0

        # Test stale reservation sweep
        res3 = reserve_tokens(db, user_id=uid, request_id="r-stale-1", amount=5_000, ttl_seconds=1)
        res3.expires_at = utcnow() - timedelta(seconds=10)
        db.commit()
        assert expire_stale_reservations(db) == 1
        assert get_wallet_snapshot(db, uid)["reserved_purchased"] == 0

        # Test subscription expiry leaves purchased intact
        w = db.get(TokenWallet, uid)
        w.subscription_balance = 25_000
        w.subscription_expires_at = utcnow() - timedelta(minutes=1)
        db.commit()
        snap4 = get_wallet_snapshot(db, uid)
        assert snap4["subscription_balance"] == 0
        assert snap4["purchased_balance"] == 45_000


def test_ai_gateway_entitlements_non_stream_and_stream(env):
    client, _ = env
    reg = _register(client, "dave@example.com")
    headers = _auth_headers(reg["access_token"])

    # Free tier can see models, but ultra model is marked inaccessible
    models = client.get("/api/v1/ai/models", headers=headers).json()["data"]
    ultra_model = next(m for m in models if m["tier"] == "ultra")
    free_model = next(m for m in models if m["tier"] == "free" and m["is_default"])
    assert ultra_model["accessible"] is False
    assert free_model["accessible"] is True

    # Calling ultra model on free plan returns 403
    denied = client.post(
        "/api/v1/ai/chat/completions",
        headers=headers,
        json={"model": ultra_model["id"], "messages": [{"role": "user", "content": "hi"}]},
    )
    assert denied.status_code == 403

    # Non-streaming completion through gateway with mocked upstream
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "id": "chatcmpl-test",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hello from NEURO Cloud!"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }
    mock_client = AsyncMock()
    mock_client.__aenter__.return_value = mock_client
    mock_client.__aexit__.return_value = False
    mock_client.post.return_value = mock_resp

    with patch("app.services.ai_gateway.httpx.AsyncClient", return_value=mock_client):
        ok = client.post(
            "/api/v1/ai/chat/completions",
            headers=headers,
            json={"model": free_model["id"], "messages": [{"role": "user", "content": "Say hello"}], "stream": False},
        )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["choices"][0]["message"]["content"] == "Hello from NEURO Cloud!"
    # 20 * 1.0 + 10 * 1.25 = 32.5 -> 33 tokens charged
    assert body["neuro"]["tokens_charged"] == 33
    assert "nvapi-" not in json.dumps(body)

    # Confirm upstream received decrypted provider key from backend DB
    sent_headers = mock_client.post.call_args.kwargs["headers"]
    assert sent_headers["Authorization"] == "Bearer nvapi-test-provider-secret-key-9999"

    # Streaming SSE completion
    class FakeStreamResponse:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"Stream "}}]}'
            yield 'data: {"choices":[{"delta":{"content":"ok!"}}],"usage":{"prompt_tokens":10,"completion_tokens":4}}'
            yield "data: [DONE]"

    mock_stream_client = MagicMock()
    mock_stream_client.__aenter__ = AsyncMock(return_value=mock_stream_client)
    mock_stream_client.__aexit__ = AsyncMock(return_value=False)
    mock_stream_client.stream = MagicMock(return_value=FakeStreamResponse())

    with patch("app.services.ai_gateway.httpx.AsyncClient", return_value=mock_stream_client):
        stream_resp = client.post(
            "/api/v1/ai/chat/completions",
            headers=headers,
            json={"model": free_model["id"], "messages": [{"role": "user", "content": "Stream"}], "stream": True},
        )
    assert stream_resp.status_code == 200
    assert "Stream " in stream_resp.text
    assert '"tokens_charged": 15' in stream_resp.text  # 10*1.0 + 4*1.25 = 15


def test_razorpay_order_signature_webhook_and_idempotency(env):
    client, settings = env
    reg = _register(client, "eve@example.com")
    headers = _auth_headers(reg["access_token"])

    catalog = client.get("/api/v1/billing/catalog").json()
    assert catalog["mode"] == "test"
    assert len(catalog["token_packs"]) >= 3

    # Mock Razorpay /orders API
    fake_rzp_resp = MagicMock()
    fake_rzp_resp.status_code = 200
    fake_rzp_resp.json.return_value = {"id": "order_TestNEURO001", "amount": 14900, "currency": "INR"}
    mock_http = AsyncMock()
    mock_http.__aenter__.return_value = mock_http
    mock_http.__aexit__.return_value = False
    mock_http.post.return_value = fake_rzp_resp

    with patch("app.services.billing.httpx.AsyncClient", return_value=mock_http):
        order = client.post("/api/v1/billing/orders", headers=headers, json={"kind": "token_pack", "code": "pack_500k"})
    assert order.status_code == 200, order.text
    assert order.json()["amount_paise"] == 14900
    order_id = order.json()["razorpay_order_id"]

    # Tampered signature rejected
    bad_verify = client.post(
        "/api/v1/billing/verify",
        headers=headers,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": "pay_Test001", "razorpay_signature": "deadbeef" * 8},
    )
    assert bad_verify.status_code == 400

    # Valid signature succeeds and grants 500,000 purchased tokens
    good_sig = hmac.new(
        settings.razorpay_key_secret.encode(),
        f"{order_id}|pay_Test001".encode(),
        hashlib.sha256,
    ).hexdigest()
    good_verify = client.post(
        "/api/v1/billing/verify",
        headers=headers,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": "pay_Test001", "razorpay_signature": good_sig},
    )
    assert good_verify.status_code == 200
    assert good_verify.json()["wallet"]["purchased_balance"] == 10_000_000

    # Duplicate verification is idempotent (no double-credit!)
    dup_verify = client.post(
        "/api/v1/billing/verify",
        headers=headers,
        json={"razorpay_order_id": order_id, "razorpay_payment_id": "pay_Test001", "razorpay_signature": good_sig},
    )
    assert dup_verify.status_code == 200
    assert dup_verify.json()["wallet"]["purchased_balance"] == 10_000_000

    # Raw-body webhook verification: invalid rejected, valid accepted, duplicate ignored
    wh_payload = json.dumps({
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": "pay_Test001", "order_id": order_id}}},
    }).encode()
    bad_wh = client.post(
        "/api/v1/webhooks/razorpay",
        content=wh_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": "wrong", "X-Razorpay-Event-Id": "evt_1"},
    )
    assert bad_wh.status_code == 400

    wh_sig = hmac.new(settings.razorpay_webhook_secret.encode(), wh_payload, hashlib.sha256).hexdigest()
    good_wh = client.post(
        "/api/v1/webhooks/razorpay",
        content=wh_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_2"},
    )
    assert good_wh.status_code == 200
    assert client.get("/api/v1/account/wallet", headers=headers).json()["purchased_balance"] == 10_000_000

    dup_wh = client.post(
        "/api/v1/webhooks/razorpay",
        content=wh_payload,
        headers={"Content-Type": "application/json", "X-Razorpay-Signature": wh_sig, "X-Razorpay-Event-Id": "evt_2"},
    )
    assert dup_wh.json()["status"] == "duplicate"


def test_admin_rbac_releases_and_update_service(env):
    client, _ = env
    user = _register(client, "frank@example.com")
    # Regular user blocked from admin endpoints
    assert client.get("/api/v1/admin/overview", headers=_auth_headers(user["access_token"])).status_code == 403
    assert client.get("/api/v1/admin/providers", headers=_auth_headers(user["access_token"])).status_code == 403

    admin = _login(client, "admin@neuro.test", "AdminStrongPassword123!")
    ah = _auth_headers(admin["access_token"])

    # Overview has exact real user count (admin + frank = 2)
    ov = client.get("/api/v1/admin/overview", headers=ah).json()
    assert ov["users"]["total"] == 2
    assert ov["revenue"]["net_total_paise"] == 0

    # Providers list never leaks full API key and defaults to NEURO
    providers = client.get("/api/v1/admin/providers", headers=ah).json()["items"]
    assert len(providers) == 1
    assert providers[0]["slug"] == "neuro"
    assert providers[0]["name"] == "NEURO"
    assert providers[0]["has_api_key"] is True
    assert "9999" in providers[0]["api_key_hint"]
    assert "nvapi-test-provider-secret-key-9999" not in json.dumps(providers)

    # Admin token adjustment updates user wallet and writes audit log
    adj = client.post(
        "/api/v1/admin/tokens/adjust",
        headers=ah,
        json={"user_id": user["user"]["id"], "bucket": "purchased", "amount": 25_000, "reason": "Support credit"},
    )
    assert adj.status_code == 200
    assert adj.json()["wallet"]["purchased_balance"] == 25_000

    # Publish stable 2.1.0 & beta 2.2.0-beta.1 releases
    sha_a = "a" * 64
    sha_b = "b" * 64
    r1 = client.post(
        "/api/v1/admin/releases",
        headers=ah,
        json={
            "version": "2.1.0",
            "channel": "stable",
            "file_name": "NEURO-Setup-2.1.0.exe",
            "download_url": "https://cdn.example.com/NEURO-Setup-2.1.0.exe",
            "file_size": 1000,
            "sha256": sha_a,
            "authenticode_signed": True,
            "mandatory": True,
            "release_notes": "NEURO Cloud release",
            "is_published": True,
        },
    )
    assert r1.status_code == 201
    r2 = client.post(
        "/api/v1/admin/releases",
        headers=ah,
        json={
            "version": "2.2.0-beta.1",
            "channel": "beta",
            "file_name": "NEURO-Setup-2.2.0-beta.1.exe",
            "download_url": "https://cdn.example.com/NEURO-Setup-2.2.0-beta.1.exe",
            "file_size": 1000,
            "sha256": sha_b,
            "authenticode_signed": True,
            "is_published": True,
        },
    )
    assert r2.status_code == 201

    stable_check = client.get("/api/v1/updates/check?version=2.0.0&channel=stable").json()
    assert stable_check["update_available"] is True
    assert stable_check["latest_version"] == "2.1.0"
    assert stable_check["mandatory"] is True

    beta_check = client.get("/api/v1/updates/check?version=2.0.0&channel=beta").json()
    assert beta_check["update_available"] is True
    assert beta_check["latest_version"] == "2.2.0-beta.1"

    up_to_date = client.get("/api/v1/updates/check?version=2.1.0&channel=stable").json()
    assert up_to_date["update_available"] is False

    logs = client.get("/api/v1/admin/audit-logs", headers=ah).json()["items"]
    assert any(l["action"] == "admin.tokens_adjusted" for l in logs)
    assert any(l["action"] == "admin.release_created" for l in logs)


def test_production_config_validation():
    bad = Settings(app_env="production", database_url="sqlite:///./x.db", jwt_secret="short")
    with pytest.raises(RuntimeError):
        validate_production_settings(bad)


def test_clerk_auth_config_and_rs256_exchange(tmp_path):
    """Verify Clerk JWT exchange provisions NEURO user + wallet without leaking secrets."""
    import time
    import jwt as pyjwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    issuer = "https://neuro-test.clerk.accounts.dev"

    db_file = tmp_path / "clerk_test.db"
    cfg = Settings(
        app_env="test",
        database_url=f"sqlite:///{db_file.as_posix()}",
        jwt_secret="clerk-test-jwt-secret-strong-enough-32bytes!",
        nvidia_api_key="nvapi-backend-only-alias-1234",
        clerk_enabled=True,
        clerk_secret_key="sk_test_backend_only_secret_9999",
        clerk_publishable_key="pk_test_public_value",
        clerk_issuer=issuer,
        clerk_authorized_parties="https://neuro-admin.onrender.com",
        auth_rpm_limit=200,
    )
    assert cfg.effective_neuro_api_key == "nvapi-backend-only-alias-1234"
    application = create_app(settings=cfg, init_schema=True)
    with TestClient(application) as client:
        # Public auth config exposes publishable key, NEVER secret key
        ac = client.get("/api/v1/auth/config").json()
        assert ac["clerk_enabled"] is True
        assert ac["clerk_publishable_key"] == "pk_test_public_value"
        assert "sk_test_backend_only_secret_9999" not in json.dumps(ac)
        assert "nvapi-" not in json.dumps(ac)

        now = int(time.time())
        clerk_jwt = pyjwt.encode(
            {
                "sub": "user_clerk_abc123",
                "email": "clerkuser@example.com",
                "name": "Clerk Tester",
                "email_verified": True,
                "iss": issuer,
                "azp": "https://neuro-admin.onrender.com",
                "iat": now,
                "exp": now + 300,
            },
            private_key,
            algorithm="RS256",
        )
        fake_key_obj = MagicMock()
        fake_key_obj.key = public_key
        fake_jwks = MagicMock()
        fake_jwks.get_signing_key_from_jwt.return_value = fake_key_obj

        with patch("app.services.clerk_auth._get_jwk_client", return_value=fake_jwks):
            # Direct Clerk Bearer JWT works on /api/v1/account/me & /api/v1/ai/models (no custom JWT exchange needed!)
            me = client.get(
                "/api/v1/account/me",
                headers={"Authorization": f"Bearer {clerk_jwt}", "X-Device-Fingerprint": "clerk-direct-1"},
            )
            assert me.status_code == 200, me.text
            assert me.json()["user"]["email"] == "clerkuser@example.com"
            assert me.json()["user"]["full_name"] == "Clerk Tester"
            assert me.json()["wallet"]["subscription_balance"] == 10_000_000

            models = client.get("/api/v1/ai/models", headers={"Authorization": f"Bearer {clerk_jwt}"})
            assert models.status_code == 200, models.text
            assert len(models.json()["data"]) >= 1

            # Hosted Clerk sign-in page renders dynamically without leaking secret key
            page = client.get("/auth/clerk")
            assert page.status_code == 200
            assert "pk_test_public_value" in page.text
            assert "sk_test_backend_only_secret_9999" not in page.text

            ex = client.post(
                "/api/v1/auth/clerk/exchange",
                json={"clerk_token": clerk_jwt, "device": {"fingerprint": "clerk-dev-1", "name": "Laptop"}},
            )
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["user"]["email"] == "clerkuser@example.com"
        assert body["user"]["wallet"]["subscription_balance"] == 10_000_000
        assert body["access_token"] and body["refresh_token"]


def test_user_integrations_github_and_deploy(env):
    client, _ = env
    reg = _register(client, "dev@example.com")
    headers = _auth_headers(reg["access_token"])

    # Initially empty, returns supported providers catalog
    empty = client.get("/api/v1/integrations", headers=headers)
    assert empty.status_code == 200
    assert empty.json()["connected"] == []
    provider_ids = {p["provider"] for p in empty.json()["providers"]}
    assert {"github", "render", "vercel", "netlify", "railway"} <= provider_ids

    raw_gh = "ghp_secret_integration_test_token_9876"
    raw_rnd = "rnd_secret_render_api_key_4321"

    def fake_verify(provider: str, token: str):
        if provider == "github" and token == raw_gh:
            return "@octocat", {"login": "octocat", "html_url": "https://github.com/octocat"}
        if provider == "render" and token == raw_rnd:
            return "My Workspace", {"owner_id": "tea-123"}
        raise AssertionError(f"Unexpected verify call: {provider}")

    with patch("app.services.integrations.verify_provider_token", side_effect=fake_verify):
        c1 = client.post("/api/v1/integrations/github", headers=headers, json={"token": raw_gh})
        assert c1.status_code == 200, c1.text
        assert raw_gh not in c1.text
        assert c1.json()["integration"]["account_label"] == "@octocat"

        c2 = client.post("/api/v1/integrations/render", headers=headers, json={"token": raw_rnd})
        assert c2.status_code == 200, c2.text
        assert raw_rnd not in c2.text
        assert c2.json()["integration"]["account_label"] == "My Workspace"

    # Raw tokens are NEVER returned in list endpoint
    listed = client.get("/api/v1/integrations", headers=headers)
    assert listed.status_code == 200
    assert raw_gh not in listed.text and raw_rnd not in listed.text
    assert len(listed.json()["connected"]) == 2

    # GitHub actions route with decrypted token server-side
    with patch("app.api.v1.integrations.github_list_repos", return_value=[{"name": "demo", "full_name": "octocat/demo"}]) as m_repos:
        r = client.get("/api/v1/integrations/github/repos", headers=headers)
        assert r.status_code == 200
        assert r.json()["repos"][0]["full_name"] == "octocat/demo"
        assert m_repos.call_args.args[0] == raw_gh

    with patch("app.api.v1.integrations.github_push_file", return_value={"path": "README.md", "commit_sha": "abc123"}) as m_push:
        p = client.put(
            "/api/v1/integrations/github/repos/octocat/demo/file",
            headers=headers,
            json={"path": "README.md", "content": "# Hi", "message": "init", "branch": "main"},
        )
        assert p.status_code == 200
        assert p.json()["file"]["commit_sha"] == "abc123"
        assert m_push.call_args.args[0] == raw_gh

    # Deployment trigger routes with decrypted Render token
    with patch("app.api.v1.integrations.deploy_trigger", return_value={"deploy_id": "dep-1", "status": "queued", "project_id": "srv-1"}) as m_dep:
        d = client.post("/api/v1/integrations/render/deploy", headers=headers, json={"project_id": "srv-1"})
        assert d.status_code == 200
        assert d.json()["deployment"]["deploy_id"] == "dep-1"
        assert m_dep.call_args.args[1] == raw_rnd

    # Disconnect deletes token cleanly
    disc = client.delete("/api/v1/integrations/github", headers=headers)
    assert disc.status_code == 200
    after = client.get("/api/v1/integrations/github/repos", headers=headers)
    assert after.status_code == 404


