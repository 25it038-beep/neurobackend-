# NEURO Cloud — SaaS Platform Backend & Admin Control Center

Centralized SaaS backend, token engine, Razorpay billing, signed desktop update service, React + TypeScript Admin Control Center, and Render deployment blueprint for **NEURO** by HS AI Solutions.

## Structure
- `backend/` — FastAPI + PostgreSQL (SQLAlchemy 2.x + Alembic) + Redis + Argon2id/JWT Auth + AI Gateway (default provider: `NEURO`, routed to `https://integrate.api.nvidia.com/v1`) + Atomic Token Ledger + Razorpay Billing & Webhooks + Update Manifest Service + Background Worker + pytest suite
- `admin/` — React + TypeScript + Vite dark-themed Admin Control Center
- `desktop-integration/` — NEURO Electron main-process cloud client, signed updater, UI script, and Authenticode signing/hashing script
- `docs/` — Architecture Report and Production Deployment Guide
- `render.yaml` — Render Blueprint deploying PostgreSQL, Redis Key Value, FastAPI API, background worker, and Admin static site

## Quick Start (Local Backend)
```bash
cd backend
cp .env.example .env
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Run tests:
```bash
cd backend
pytest
```

## Deploy to Render
Push this repo to GitHub and create a new **Blueprint** on Render pointing to `render.yaml`. See [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md) for required secret environment variables and Razorpay webhook setup.
