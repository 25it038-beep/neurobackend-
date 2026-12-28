# NEURO Cloud — Architecture Report

**Date:** 2026-12-28  
**Author:** Principal Architect / Autonomous Engineering Agent  
**Target Product:** NEURO Desktop (`v2.0.0`, HS AI Solutions) → Commercial SaaS Platform  

---

## 1. Existing Desktop Application Inspection (Stage 1)

| Property | Finding |
|---|---|
| Executable | `C:\Users\harsh\Downloads\NEURO\NEURO.exe` (250.8 MB, Electron unpacked, `asar` disabled) |
| Installer | `C:\Users\harsh\Downloads\NEURO-Setup.exe` (349.9 MB) |
| Package Metadata | `name: "neuro-desktop"`, `productName: "NEURO"`, `version: "2.0.0"`, `main: "app/neuro-main.js"` |
| Product Identity | `com.hsaisolutions.neuro`, created by Harshan Seliyan (HS AI Solutions) |
| UI Architecture | Dark glassmorphic notch (`neuro.html`, `neuro.css`, `neuro-core.js`, `neuro-voice.js`, `neuro-panels.js`, `neuro-settings.js`, `neuro-boot.js`), 7 tabs (`chat`, `voice`, `music`, `notifications`, `dashboard`, `desktop`, `settings`) |
| Preload / Security | Strict allowlisted IPC channels (`EVENTS`, `INVOKE`, `SEND`) in `app/neuro-preload.js`; `trusted(event)` checks in `app/neuro-main.js`; CSP `connect-src 'self'` in `neuro.html` |
| Current AI Routing | `getClient()` in `app/neuro-main.js` chooses between `LlamaLocal` (`127.0.0.1:8179/v1`) and `NvidiaClient` (`https://integrate.api.nvidia.com/v1` with local user-entered `nvapi-` key encrypted via DPAPI/`safeStorage`) |
| Agent & Subsystems | `NeuroAgentLoop`, `Planner`, `CheckpointManager`, `OfficeAutomation`, `KaggleAgent`, `PowerPointAgent`, `DevAgent`, `QuizAgent`, `OpenDiveBridge`, `LocalVoice` (Whisper + Kokoro), `WinHelper`, `Cua` |
| Legacy Updater | `app/updates.js` exists from upstream OpenDive (`elreco/opendive` GitHub Releases) and is **not wired** into `neuro-main.js` |
| Original Backup | `c:\Users\harsh\Downloads\neuro-cloud\backups\desktop-app-original\` (106 files, SHA-256 manifest at `backups/desktop-app-original.sha256`) |

### Key Constraints Preserved
1. **Do NOT rebuild the Electron binary** — update unpacked JS/HTML/CSS under `NEURO\resources\app\` while preserving every existing feature (voice, music, reminders, notifications, dashboard, desktop/CUA automation, OpenDive workflows, Office/Kaggle/Dev/Quiz/PowerPoint agents, local GGUF inference).
2. **Keep renderer CSP strict (`connect-src 'self'`)** — all NEURO Cloud HTTPS requests, token refreshes, SSE streaming, Razorpay checkout launching, and update downloads run in the **Electron main process**.
3. **Never embed AI provider or billing secrets** in the desktop client. Cloud inference routes exclusively through `NEURO Cloud Backend`.
4. **Preserve local inference mode** (`local.modelMode === "local"`) untouched for offline/private use.

---

## 2. Target System Architecture

```
+----------------------------+          HTTPS / SSE          +------------------------------+
|  NEURO Desktop (Electron)  | ----------------------------> |   NEURO Cloud API (FastAPI)  |
|  - Cloud Auth & Account UI |                               |   - Auth & Rotating Refresh  |
|  - Device Registration     | <---------------------------- |   - Atomic Token Engine      |
|  - Cloud AI Client (main)  |   JWT + Streamed Completions  |   - Multi-Provider AI Gateway|
|  - Local GGUF (preserved)  |                               |   - Razorpay Billing/Webhooks|
|  - Signed Auto-Updater     |                               |   - Update Manifest Service  |
+----------------------------+                               |   - RBAC Admin APIs & Audit  |
                                                             +-------+--------------+-------+
+----------------------------+          HTTPS / JSON                 |              |
| NEURO Admin Control Center | --------------------------------------+              |
|  (React + TypeScript + Vite)                                       v              v
+----------------------------+                              +---------------+ +-----------+
                                                            |  PostgreSQL   | |   Redis   |
+----------------------------+          Webhooks            | (SQLAlchemy + | | RateLimit |
|         Razorpay           | ---------------------------> |   Alembic)    | |  & Cache  |
+----------------------------+    Raw-body HMAC-SHA256      +---------------+ +-----------+
                                                                    |
+----------------------------+                                      v
|  S3 / R2 Object Storage    | <-------------------------- Signed Installers & Releases
|  (Signed EXE + SHA-256)    |                             (Authenticode + SHA-256)
+----------------------------+
```

---

## 3. Monorepo Layout (`c:\Users\harsh\Downloads\neuro-cloud\`)

```
neuro-cloud/
├── backend/                     # FastAPI SaaS API & Background Worker
│   ├── alembic/                 # Database migrations (env.py + versions/)
│   ├── alembic.ini
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py              # FastAPI factory, middleware, routers, /healthz
│   │   ├── core/                # config, security (Argon2id/JWT/Fernet), logging, redis, rate_limit
│   │   ├── db/                  # SQLAlchemy Base, session, engine, seed (plans/packs/models only)
│   │   ├── models/              # ORM models (15+ normalized tables)
│   │   ├── schemas/             # Pydantic v2 strict request/response schemas
│   │   ├── services/            # auth, tokens, ai_gateway, providers, billing, updates, audit, storage
│   │   ├── api/v1/              # auth, account, devices, ai, billing, updates, admin, webhooks
│   │   └── workers/             # renewal, reservation expiry sweep, cleanup
│   └── tests/                   # pytest integration & security test suite
├── admin/                       # React + TypeScript + Vite Dark Admin Control Center
├── desktop-integration/         # Copy of integrated desktop cloud modules + installer signing scripts
├── docs/                        # Architecture report, deployment guide, security checklist
├── backups/                     # Untouched original NEURO desktop source + SHA-256 manifest
└── render.yaml                  # Render Blueprint (API, Postgres, Redis, Admin Static Site, Worker)
```

---

## 4. Database Schema Highlights (PostgreSQL + SQLAlchemy 2.x + Alembic)

1. **`users`**: `id` (UUID), `email` (unique, citext/lower), `password_hash` (Argon2id), `full_name`, `role` (`user`, `support`, `admin`, `superadmin`), `status` (`active`, `suspended`, `deleted`), `email_verified`, `created_at`, `last_login_at`.
2. **`refresh_tokens`**: `id`, `user_id`, `device_id`, `token_hash` (SHA-256), `family_id` (reuse detection), `expires_at`, `revoked_at`, `replaced_by_id`.
3. **`devices`**: `id`, `user_id`, `device_fingerprint` (SHA-256), `name`, `platform`, `arch`, `app_version`, `last_seen_at`, `revoked_at`.
4. **`plans`**: `code` (`free`, `pro`, `ultra`), `name`, `price_inr_paise`, `billing_period`, `monthly_token_allowance`, `max_devices`, `rpm_limit`, `tpm_limit`, `allowed_tiers`, `features_json`, `active`.
5. **`subscriptions`**: `id`, `user_id`, `plan_id`, `status` (`active`, `past_due`, `cancelled`, `expired`), `provider_subscription_id`, `current_period_start`, `current_period_end`, `cancel_at_period_end`.
6. **`token_wallets`**: `user_id` (PK), `subscription_balance`, `purchased_balance`, `reserved_subscription`, `reserved_purchased`, `subscription_expires_at`, `updated_at`, `version` (optimistic + `SELECT ... FOR UPDATE` row lock).
7. **`token_reservations`**: `id`, `user_id`, `request_id` (unique idempotency key), `sub_reserved`, `pur_reserved`, `status` (`held`, `settled`, `released`, `expired`), `expires_at`, `created_at`, `settled_at`.
8. **`token_ledger`**: Append-only double-entry style ledger: `id`, `user_id`, `bucket` (`subscription` | `purchased`), `entry_type` (`grant`, `renewal`, `purchase`, `reservation_hold`, `consumption_settle`, `reservation_release`, `refund`, `admin_adjustment`, `expiry`), `amount` (signed int64), `balance_after`, `reference_type`, `reference_id`, `idempotency_key` (unique), `description`, `created_at`.
9. **`ai_providers`**: `id`, `slug` (unique), `name`, `provider_type` (`nvidia`, `openai`, `openrouter`, `deepseek`, `anthropic`, `custom`), `base_url`, `api_key_encrypted` (Fernet/AES-256 using server `ENCRYPTION_KEY`), `api_key_hint`, `enabled`, `priority`, `timeout_seconds`, `max_retries`.
10. **`ai_models`**: `id`, `provider_id`, `model_id` (unique), `display_name`, `tier` (`free`, `pro`, `ultra`), `input_cost_per_1m_usd`, `output_cost_per_1m_usd`, `input_token_multiplier`, `output_token_multiplier`, `context_window`, `supports_tools`, `supports_vision`, `supports_streaming`, `enabled`, `is_default`.
11. **`ai_requests`**: `id`, `user_id`, `device_id`, `model_id`, `provider_id`, `reservation_id`, `request_id` (unique), `status`, `stream`, `prompt_tokens`, `completion_tokens`, `total_tokens`, `neuro_tokens_charged`, `provider_cost_usd`, `latency_ms`, `error_code`, `created_at`.
12. **`token_packs`**: `code`, `name`, `tokens`, `price_inr_paise`, `currency`, `active`, `sort_order`.
13. **`payments`**: `id`, `user_id`, `kind` (`token_pack` | `subscription`), `reference_code`, `razorpay_order_id` (unique), `razorpay_payment_id` (unique), `razorpay_subscription_id`, `amount_paise`, `currency`, `status` (`created`, `authorized`, `captured`, `failed`, `refunded`, `partially_refunded`), `refunded_paise`, `fulfilled_at`, `idempotency_key` (unique), `metadata_json`, `created_at`.
14. **`webhook_events`**: `id`, `provider` (`razorpay`), `event_id` (unique), `event_type`, `signature_valid`, `payload_json`, `status` (`received`, `processed`, `ignored`, `failed`), `error_message`, `processed_at`.
15. **`app_releases`**: `id`, `version`, `channel` (`stable` | `beta`), `platform` (`win32`), `arch` (`x64`), `object_key`, `download_url`, `file_size`, `sha256`, `authenticode_thumbprint`, `authenticode_signed`, `mandatory`, `min_supported_version`, `release_notes`, `is_published`, `published_at`.
16. **`rate_limit_configs`**: `id`, `scope` (`global`, `plan:free`, `plan:pro`, `plan:ultra`, `endpoint:auth`), `requests_per_minute`, `tokens_per_minute`, `concurrent_requests`, `updated_by`.
17. **`audit_logs`**: Immutable append-only log: `id`, `actor_user_id`, `actor_email`, `actor_role`, `action`, `target_type`, `target_id`, `ip_address`, `user_agent`, `request_id`, `before_json`, `after_json`, `created_at`.

---

## 5. Security Architecture
- **Password Hashing**: `Argon2id` (`argon2-cffi`, time_cost=3, memory_cost=65536, parallelism=4).
- **JWT Tokens**: Short-lived HS256/EdDSA access tokens (15 min) + opaque CSPRNG refresh tokens (30 days) stored SHA-256 hashed in DB with **family-based rotation & reuse detection** (replaying a rotated token revokes the entire family).
- **Secret Protection**: Provider API keys encrypted at rest with Fernet (`ENCRYPTION_KEY`) in PostgreSQL; never returned in full to Admin UI or Desktop. Zero secrets in desktop EXE.
- **Double-Spend Prevention**: `SELECT ... FOR UPDATE` row locking on `token_wallets` (with deterministic ordering + unique `idempotency_key` on `token_ledger`, `token_reservations`, `payments`, and `webhook_events`). Subscription balance is reserved/consumed **before** purchased balance.
- **Razorpay Security**: Server-side order creation from catalog prices (never client-supplied amounts), HMAC-SHA256 verification of checkout signature (`order_id|payment_id`) with `hmac.compare_digest`, raw-body webhook HMAC-SHA256 verification with `X-Razorpay-Signature`, idempotent fulfillment.
- **Update Security**: Server-issued release manifests checked against `sha256` AND Windows Authenticode signature (`Get-AuthenticodeSignature`) before running installer; backup of previous app state before upgrade + rollback helper.
- **RBAC**: Explicit dependency guards (`require_role("admin", "superadmin")`, `require_role("superadmin")`) on all `/api/v1/admin/*` endpoints.
- **Rate Limiting**: Redis sliding-window counters (with automatic in-memory fallback only for local dev/tests when Redis URL is absent, never bypassing enforcement).
