# NEURO Cloud — Production Deployment Guide (Render + Razorpay + S3/R2)

## 1. Prerequisites
- GitHub repository containing `c:\Users\harsh\Downloads\neuro-cloud\`
- Render account with Blueprint deployments enabled
- Razorpay account (**Test Mode** first)
- S3-compatible Object Storage (Cloudflare R2, Backblaze B2, or AWS S3) for signed Windows installers
- Optional: Windows Code Signing Certificate (OV/EV) for Authenticode signing

## 2. Generate Production Secrets
Run locally (never commit outputs):
```bash
python -c "from cryptography.fernet import Fernet; print('ENCRYPTION_KEY=' + Fernet.generate_key().decode())"
python -c "import secrets; print('JWT_SECRET=' + secrets.token_urlsafe(48))"
```

## 3. Deploy to Render
1. Push `neuro-cloud/` to a private GitHub repository.
2. In Render Dashboard → **New → Blueprint** → select the repo (`render.yaml` is auto-detected).
3. Set the required secret env vars on `neuro-cloud-api`:
   - `ENCRYPTION_KEY`
   - `CORS_ORIGINS` (e.g. `https://neuro-admin.onrender.com`)
   - `PUBLIC_API_URL` (e.g. `https://neuro-cloud-api.onrender.com`)
   - `RAZORPAY_MODE=test`
   - `RAZORPAY_KEY_ID` (`rzp_test_...`)
   - `RAZORPAY_KEY_SECRET`
   - `RAZORPAY_WEBHOOK_SECRET`
   - `STORAGE_*` credentials
   - `BOOTSTRAP_ADMIN_EMAIL` & `BOOTSTRAP_ADMIN_PASSWORD` (first deploy only; remove password afterward)
   - `BOOTSTRAP_NEURO_API_KEY` or `NVIDIA_API_KEY` (backend-only; stored encrypted in PostgreSQL as default provider `NEURO`, routed to `https://integrate.api.nvidia.com/v1`, **never** embedded in the desktop EXE)
   - `CLERK_ENABLED=true`, `CLERK_SECRET_KEY`, `CLERK_PUBLISHABLE_KEY`, `CLERK_ISSUER`, `CLERK_JWKS_URL`, `CLERK_AUTHORIZED_PARTIES`, `CLERK_WEBHOOK_SECRET` (backend-only Clerk verification & sync — **never** embed `CLERK_SECRET_KEY` in the desktop EXE)
4. Set `VITE_API_BASE_URL` on `neuro-admin` to your API URL.
5. Verify deployment:
   - `GET https://<api>/healthz` → `{"status":"ok",...}`
   - `GET https://<api>/readyz` → `database.connected: true`, `redis.connected: true`

## 4. Configure Razorpay Webhooks (Test Mode First)
1. Razorpay Dashboard → **Settings → Webhooks → Add New Webhook**
2. URL: `https://<api>/api/v1/webhooks/razorpay`
3. Secret: same value as `RAZORPAY_WEBHOOK_SECRET`
4. Events: `payment.captured`, `order.paid`, `payment.failed`, `refund.processed`
5. Run test purchases and confirm idempotent ledger fulfillment before switching `RAZORPAY_MODE=live`.

## 5. Publish Signed Desktop Releases
1. Run `desktop-integration/sign-and-hash-release.ps1` against the installer `.exe`.
2. Upload the signed `.exe` to S3/R2 object storage.
3. In NEURO Admin Control Center → **App Releases**, paste the HTTPS URL (or `object_key`), `sha256`, `file_size`, and check **Authenticode signed** before publishing.

## 6. Backups & Rollback
- Enable Render PostgreSQL Point-in-Time Recovery / automated daily backups.
- Desktop updater backs up `resources/app` into `%LOCALAPPDATA%\NEURO\update-backups\` before launching any installer; users can restore via Settings → NEURO Cloud → **Rollback**.
- Original pre-SaaS desktop snapshot is preserved at `neuro-cloud/backups/desktop-app-original/` with SHA-256 manifest.
