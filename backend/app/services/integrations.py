"""Service layer for user-connected GitHub & deployment platform integrations.

All personal access tokens / API keys are Fernet-encrypted at rest in PostgreSQL
and never returned to desktop clients or exposed in logs.
"""
from __future__ import annotations

import base64
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import AppError, NotFoundError
from app.core.security import decrypt_secret, encrypt_secret, mask_secret
from app.db.base import utcnow
from app.models.entities import UserIntegration

SUPPORTED_PROVIDERS: dict[str, dict[str, Any]] = {
    "github": {
        "provider": "github",
        "name": "GitHub",
        "category": "source_control",
        "token_label": "Personal Access Token (repo scope)",
        "docs_url": "https://github.com/settings/tokens/new?scopes=repo",
        "capabilities": ["list_repos", "create_repo", "push_file", "list_branches"],
    },
    "render": {
        "provider": "render",
        "name": "Render",
        "category": "deployment",
        "token_label": "Render API Key",
        "docs_url": "https://dashboard.render.com/u/settings#api-keys",
        "capabilities": ["list_projects", "trigger_deploy", "list_deploys"],
    },
    "vercel": {
        "provider": "vercel",
        "name": "Vercel",
        "category": "deployment",
        "token_label": "Vercel Access Token",
        "docs_url": "https://vercel.com/account/tokens",
        "capabilities": ["list_projects", "trigger_deploy", "list_deploys"],
    },
    "netlify": {
        "provider": "netlify",
        "name": "Netlify",
        "category": "deployment",
        "token_label": "Netlify Personal Access Token",
        "docs_url": "https://app.netlify.com/user/applications#personal-access-tokens",
        "capabilities": ["list_projects", "trigger_deploy", "list_deploys"],
    },
    "railway": {
        "provider": "railway",
        "name": "Railway",
        "category": "deployment",
        "token_label": "Railway API Token",
        "docs_url": "https://railway.com/account/tokens",
        "capabilities": ["list_projects"],
    },
}

HTTP_TIMEOUT = httpx.Timeout(20.0, connect=8.0)


def _normalize_provider(provider: str) -> str:
    key = provider.strip().lower()
    if key not in SUPPORTED_PROVIDERS:
        raise AppError(
            f"Unsupported integration provider '{provider}'. Supported: {', '.join(SUPPORTED_PROVIDERS)}."
        )
    return key


def _get_integration_or_404(db: Session, user_id: str, provider: str) -> UserIntegration:
    rec = db.scalar(
        select(UserIntegration).where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == provider,
            UserIntegration.enabled.is_(True),
        )
    )
    if not rec or not rec.token_encrypted:
        raise NotFoundError(
            f"{SUPPORTED_PROVIDERS[provider]['name']} is not connected. Connect it in NEURO Cloud Integrations first."
        )
    return rec


def get_decrypted_token(db: Session, user_id: str, provider: str, settings: Settings) -> tuple[UserIntegration, str]:
    key = _normalize_provider(provider)
    rec = _get_integration_or_404(db, user_id, key)
    token = decrypt_secret(rec.token_encrypted, settings)
    if not token:
        raise AppError(
            f"Stored {SUPPORTED_PROVIDERS[key]['name']} token could not be decrypted. Please reconnect.",
            status_code=500,
            code="integration_decrypt_failed",
        )
    return rec, token


def serialize_integration(rec: UserIntegration) -> dict[str, Any]:
    info = SUPPORTED_PROVIDERS.get(rec.provider, {})
    return {
        "id": rec.id,
        "provider": rec.provider,
        "name": info.get("name", rec.provider.title()),
        "category": info.get("category", "deployment"),
        "account_label": rec.account_label,
        "token_hint": rec.token_hint,
        "enabled": rec.enabled,
        "metadata": rec.metadata_json or {},
        "capabilities": info.get("capabilities", []),
        "last_verified_at": rec.last_verified_at,
        "updated_at": rec.updated_at,
    }


def _upstream_error(provider: str, resp: httpx.Response) -> AppError:
    label = SUPPORTED_PROVIDERS[provider]["name"]
    if resp.status_code in (401, 403):
        return AppError(
            f"{label} rejected the token (HTTP {resp.status_code}). Check token permissions and try again.",
            status_code=400,
            code="integration_auth_failed",
        )
    detail = ""
    try:
        data = resp.json()
        if isinstance(data, dict):
            detail = str(data.get("message") or data.get("error", {}).get("message") or data.get("error") or "")
    except Exception:
        detail = ""
    msg = f"{label} API returned HTTP {resp.status_code}."
    if detail:
        msg += f" {detail[:200]}"
    return AppError(msg, status_code=502, code="integration_upstream_error")


def verify_provider_token(provider: str, token: str) -> tuple[str, dict[str, Any]]:
    """Verify a user token live against the upstream API. Returns (account_label, metadata)."""
    key = _normalize_provider(provider)
    tok = token.strip()
    if len(tok) < 8:
        raise AppError("Token appears too short or invalid.")

    try:
        with httpx.Client(timeout=HTTP_TIMEOUT) as client:
            if key == "github":
                resp = client.get(
                    "https://api.github.com/user",
                    headers={
                        "Authorization": f"Bearer {tok}",
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                )
                if resp.status_code != 200:
                    raise _upstream_error(key, resp)
                u = resp.json()
                login = str(u.get("login") or "github-user")
                return f"@{login}", {
                    "login": login,
                    "name": u.get("name") or login,
                    "html_url": u.get("html_url") or f"https://github.com/{login}",
                    "avatar_url": u.get("avatar_url") or "",
                }

            if key == "render":
                resp = client.get(
                    "https://api.render.com/v1/owners?limit=5",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                )
                if resp.status_code != 200:
                    raise _upstream_error(key, resp)
                owners = resp.json() or []
                first = owners[0].get("owner", owners[0]) if owners and isinstance(owners[0], dict) else {}
                label = str(first.get("name") or first.get("email") or "Render Workspace")
                return label, {
                    "owner_id": first.get("id") or "",
                    "email": first.get("email") or "",
                    "type": first.get("type") or "",
                }

            if key == "vercel":
                resp = client.get(
                    "https://api.vercel.com/v2/user",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                )
                if resp.status_code != 200:
                    raise _upstream_error(key, resp)
                u = (resp.json() or {}).get("user", {})
                username = str(u.get("username") or u.get("email") or "vercel-user")
                return username, {
                    "username": username,
                    "email": u.get("email") or "",
                    "name": u.get("name") or username,
                }

            if key == "netlify":
                resp = client.get(
                    "https://api.netlify.com/api/v1/user",
                    headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"},
                )
                if resp.status_code != 200:
                    raise _upstream_error(key, resp)
                u = resp.json() or {}
                label = str(u.get("slug") or u.get("email") or u.get("full_name") or "netlify-user")
                return label, {
                    "email": u.get("email") or "",
                    "full_name": u.get("full_name") or label,
                }

            if key == "railway":
                resp = client.post(
                    "https://backboard.railway.com/graphql/v2",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json={"query": "query { me { id name email } }"},
                )
                if resp.status_code != 200:
                    raise _upstream_error(key, resp)
                body = resp.json() or {}
                if body.get("errors"):
                    raise AppError(
                        "Railway rejected the API token.",
                        status_code=400,
                        code="integration_auth_failed",
                    )
                me = (body.get("data") or {}).get("me") or {}
                label = str(me.get("name") or me.get("email") or "Railway Account")
                return label, {"id": me.get("id") or "", "email": me.get("email") or ""}
    except AppError:
        raise
    except httpx.HTTPError as exc:
        raise AppError(
            f"Could not reach {SUPPORTED_PROVIDERS[key]['name']} API: {exc.__class__.__name__}.",
            status_code=502,
            code="integration_network_error",
        ) from exc

    raise AppError("Unsupported provider.")


def upsert_integration(
    db: Session,
    *,
    user_id: str,
    provider: str,
    raw_token: str,
    settings: Settings,
) -> UserIntegration:
    key = _normalize_provider(provider)
    account_label, metadata = verify_provider_token(key, raw_token)
    now = utcnow()
    rec = db.scalar(
        select(UserIntegration).where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == key,
        )
    )
    if rec is None:
        rec = UserIntegration(
            user_id=user_id,
            provider=key,
            account_label=account_label,
            token_encrypted=encrypt_secret(raw_token.strip(), settings),
            token_hint=mask_secret(raw_token.strip()),
            metadata_json=metadata,
            enabled=True,
            last_verified_at=now,
        )
        db.add(rec)
    else:
        rec.account_label = account_label
        rec.token_encrypted = encrypt_secret(raw_token.strip(), settings)
        rec.token_hint = mask_secret(raw_token.strip())
        rec.metadata_json = metadata
        rec.enabled = True
        rec.last_verified_at = now
    db.flush()
    return rec


# ---------------------------------------------------------------------------
# GitHub operations
# ---------------------------------------------------------------------------

def _gh_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def github_list_repos(token: str, limit: int = 30) -> list[dict[str, Any]]:
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        resp = client.get(
            "https://api.github.com/user/repos",
            headers=_gh_headers(token),
            params={"per_page": min(max(limit, 1), 100), "sort": "updated"},
        )
        if resp.status_code != 200:
            raise _upstream_error("github", resp)
        return [
            {
                "id": r.get("id"),
                "name": r.get("name"),
                "full_name": r.get("full_name"),
                "private": bool(r.get("private")),
                "default_branch": r.get("default_branch") or "main",
                "html_url": r.get("html_url"),
                "description": r.get("description") or "",
                "updated_at": r.get("updated_at"),
            }
            for r in (resp.json() or [])
        ]


def github_create_repo(
    token: str, *, name: str, description: str = "", private: bool = True
) -> dict[str, Any]:
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        resp = client.post(
            "https://api.github.com/user/repos",
            headers=_gh_headers(token),
            json={"name": name.strip(), "description": description.strip(), "private": bool(private), "auto_init": True},
        )
        if resp.status_code not in (200, 201):
            raise _upstream_error("github", resp)
        r = resp.json()
        return {
            "id": r.get("id"),
            "name": r.get("name"),
            "full_name": r.get("full_name"),
            "private": bool(r.get("private")),
            "default_branch": r.get("default_branch") or "main",
            "html_url": r.get("html_url"),
            "clone_url": r.get("clone_url"),
        }


def github_list_branches(token: str, owner: str, repo: str) -> list[dict[str, Any]]:
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        resp = client.get(
            f"https://api.github.com/repos/{owner}/{repo}/branches",
            headers=_gh_headers(token),
            params={"per_page": 50},
        )
        if resp.status_code != 200:
            raise _upstream_error("github", resp)
        return [{"name": b.get("name"), "protected": bool(b.get("protected"))} for b in (resp.json() or [])]


def github_push_file(
    token: str,
    *,
    owner: str,
    repo: str,
    path: str,
    content: str,
    message: str,
    branch: str = "main",
) -> dict[str, Any]:
    clean_path = path.lstrip("/")
    url = f"https://api.github.com/repos/{owner}/{repo}/contents/{clean_path}"
    payload: dict[str, Any] = {
        "message": message.strip() or f"Update {clean_path} via NEURO AI",
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": branch.strip() or "main",
    }
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        existing = client.get(url, headers=_gh_headers(token), params={"ref": payload["branch"]})
        if existing.status_code == 200:
            payload["sha"] = existing.json().get("sha")
        resp = client.put(url, headers=_gh_headers(token), json=payload)
        if resp.status_code not in (200, 201):
            raise _upstream_error("github", resp)
        data = resp.json() or {}
        return {
            "path": (data.get("content") or {}).get("path", clean_path),
            "sha": (data.get("content") or {}).get("sha"),
            "html_url": (data.get("content") or {}).get("html_url"),
            "commit_sha": (data.get("commit") or {}).get("sha"),
        }


# ---------------------------------------------------------------------------
# Deployment platform operations (Render / Vercel / Netlify / Railway)
# ---------------------------------------------------------------------------

def deploy_list_projects(provider: str, token: str) -> list[dict[str, Any]]:
    key = _normalize_provider(provider)
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        if key == "render":
            resp = client.get(
                "https://api.render.com/v1/services",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"limit": 30},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            out = []
            for item in resp.json() or []:
                s = item.get("service", item) if isinstance(item, dict) else {}
                out.append(
                    {
                        "id": s.get("id"),
                        "name": s.get("name"),
                        "type": s.get("type"),
                        "url": (s.get("serviceDetails") or {}).get("url") or "",
                        "updated_at": s.get("updatedAt"),
                    }
                )
            return out

        if key == "vercel":
            resp = client.get(
                "https://api.vercel.com/v9/projects",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"limit": 30},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            return [
                {
                    "id": p.get("id"),
                    "name": p.get("name"),
                    "framework": p.get("framework") or "",
                    "url": f"https://{p.get('name')}.vercel.app" if p.get("name") else "",
                    "updated_at": p.get("updatedAt"),
                }
                for p in ((resp.json() or {}).get("projects") or [])
            ]

        if key == "netlify":
            resp = client.get(
                "https://api.netlify.com/api/v1/sites",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"per_page": 30},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            return [
                {
                    "id": s.get("id"),
                    "name": s.get("name"),
                    "url": s.get("ssl_url") or s.get("url") or "",
                    "updated_at": s.get("updated_at"),
                }
                for s in (resp.json() or [])
            ]

        if key == "railway":
            resp = client.post(
                "https://backboard.railway.com/graphql/v2",
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"query": "query { projects(first: 30) { edges { node { id name updatedAt } } } }"},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            edges = (((resp.json() or {}).get("data") or {}).get("projects") or {}).get("edges") or []
            return [
                {
                    "id": (e.get("node") or {}).get("id"),
                    "name": (e.get("node") or {}).get("name"),
                    "url": "",
                    "updated_at": (e.get("node") or {}).get("updatedAt"),
                }
                for e in edges
            ]

    raise AppError(f"Listing projects is not supported for '{provider}'.")


def deploy_trigger(provider: str, token: str, *, project_id: str, clear_cache: bool = False) -> dict[str, Any]:
    key = _normalize_provider(provider)
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        if key == "render":
            resp = client.post(
                f"https://api.render.com/v1/services/{project_id}/deploys",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                json={"clearCache": "clear" if clear_cache else "do_not_clear"},
            )
            if resp.status_code not in (200, 201, 202):
                raise _upstream_error(key, resp)
            d = resp.json() or {}
            return {"deploy_id": d.get("id"), "status": d.get("status") or "queued", "project_id": project_id}

        if key == "netlify":
            resp = client.post(
                f"https://api.netlify.com/api/v1/sites/{project_id}/builds",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                json={"clear_cache": clear_cache},
            )
            if resp.status_code not in (200, 201, 202):
                raise _upstream_error(key, resp)
            d = resp.json() or {}
            return {"deploy_id": d.get("deploy_id") or d.get("id"), "status": "building", "project_id": project_id}

        if key == "vercel":
            # Re-trigger latest deployment for the project
            deps = client.get(
                "https://api.vercel.com/v6/deployments",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"projectId": project_id, "limit": 1},
            )
            if deps.status_code != 200:
                raise _upstream_error(key, deps)
            items = (deps.json() or {}).get("deployments") or []
            if not items:
                raise NotFoundError("No existing Vercel deployments found for this project to redeploy.")
            latest = items[0]
            resp = client.post(
                "https://api.vercel.com/v13/deployments",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                json={"name": latest.get("name"), "deploymentId": latest.get("uid"), "target": "production"},
            )
            if resp.status_code not in (200, 201, 202):
                raise _upstream_error(key, resp)
            d = resp.json() or {}
            return {
                "deploy_id": d.get("id"),
                "status": d.get("readyState") or "QUEUED",
                "url": f"https://{d.get('url')}" if d.get("url") else "",
                "project_id": project_id,
            }

    raise AppError(f"Triggering deploys via API is not supported for '{provider}'.")


def deploy_list_history(provider: str, token: str, *, project_id: str, limit: int = 10) -> list[dict[str, Any]]:
    key = _normalize_provider(provider)
    with httpx.Client(timeout=HTTP_TIMEOUT) as client:
        if key == "render":
            resp = client.get(
                f"https://api.render.com/v1/services/{project_id}/deploys",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"limit": min(max(limit, 1), 30)},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            out = []
            for item in resp.json() or []:
                d = item.get("deploy", item) if isinstance(item, dict) else {}
                out.append(
                    {
                        "id": d.get("id"),
                        "status": d.get("status"),
                        "created_at": d.get("createdAt"),
                        "finished_at": d.get("finishedAt"),
                    }
                )
            return out

        if key == "vercel":
            resp = client.get(
                "https://api.vercel.com/v6/deployments",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"projectId": project_id, "limit": min(max(limit, 1), 30)},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            return [
                {
                    "id": d.get("uid"),
                    "status": d.get("state") or d.get("readyState"),
                    "url": f"https://{d.get('url')}" if d.get("url") else "",
                    "created_at": d.get("created"),
                }
                for d in ((resp.json() or {}).get("deployments") or [])
            ]

        if key == "netlify":
            resp = client.get(
                f"https://api.netlify.com/api/v1/sites/{project_id}/deploys",
                headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
                params={"per_page": min(max(limit, 1), 30)},
            )
            if resp.status_code != 200:
                raise _upstream_error(key, resp)
            return [
                {
                    "id": d.get("id"),
                    "status": d.get("state"),
                    "url": d.get("deploy_ssl_url") or d.get("url") or "",
                    "created_at": d.get("created_at"),
                }
                for d in (resp.json() or [])
            ]

    raise AppError(f"Deploy history is not supported for '{provider}'.")
