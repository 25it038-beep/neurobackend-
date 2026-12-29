"""User-connected GitHub & deployment platform routes (encrypted server-side tokens)."""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import AuthContext, get_auth_context
from app.core.config import Settings, get_settings
from app.core.errors import NotFoundError
from app.db.session import get_db
from app.models.entities import UserIntegration
from app.services.audit import log_audit
from app.services.integrations import (
    SUPPORTED_PROVIDERS,
    deploy_list_history,
    deploy_list_projects,
    deploy_trigger,
    get_decrypted_token,
    github_create_repo,
    github_list_branches,
    github_list_repos,
    github_push_file,
    serialize_integration,
    upsert_integration,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


class ConnectIntegrationRequest(BaseModel):
    token: str = Field(..., min_length=8, max_length=512)


class CreateRepoRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)
    private: bool = True


class PushFileRequest(BaseModel):
    path: str = Field(..., min_length=1, max_length=300)
    content: str = Field(..., max_length=2_000_000)
    message: str = Field(default="Update via NEURO AI", max_length=240)
    branch: str = Field(default="main", max_length=120)


class TriggerDeployRequest(BaseModel):
    project_id: str = Field(..., min_length=1, max_length=160)
    clear_cache: bool = False


@router.get("")
def list_integrations(
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    rows = db.scalars(
        select(UserIntegration)
        .where(UserIntegration.user_id == ctx.user.id)
        .order_by(UserIntegration.provider.asc())
    ).all()
    return {
        "connected": [serialize_integration(r) for r in rows],
        "providers": list(SUPPORTED_PROVIDERS.values()),
    }


@router.post("/{provider}")
def connect_integration(
    provider: str,
    body: ConnectIntegrationRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    rec = upsert_integration(
        db,
        user_id=ctx.user.id,
        provider=provider,
        raw_token=body.token,
        settings=settings,
    )
    log_audit(
        db,
        action="integration.connected",
        actor=ctx.user,
        target_type="user_integration",
        target_id=rec.id,
        ip_address=ctx.ip_address,
        after={"provider": rec.provider, "account_label": rec.account_label, "token_hint": rec.token_hint},
    )
    db.commit()
    return {"ok": True, "integration": serialize_integration(rec)}


@router.delete("/{provider}")
def disconnect_integration(
    provider: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
):
    key = provider.strip().lower()
    rec = db.scalar(
        select(UserIntegration).where(
            UserIntegration.user_id == ctx.user.id,
            UserIntegration.provider == key,
        )
    )
    if not rec:
        raise NotFoundError(f"No connected integration found for '{key}'.")
    info = {"provider": rec.provider, "account_label": rec.account_label}
    db.delete(rec)
    log_audit(
        db,
        action="integration.disconnected",
        actor=ctx.user,
        target_type="user_integration",
        target_id=rec.id,
        ip_address=ctx.ip_address,
        before=info,
    )
    db.commit()
    return {"ok": True, "provider": key}


# --- GitHub AI Actions ---

@router.get("/github/repos")
def list_github_repos(
    limit: int = Query(default=30, ge=1, le=100),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    rec, token = get_decrypted_token(db, ctx.user.id, "github", settings)
    repos = github_list_repos(token, limit=limit)
    return {"account": rec.account_label, "repos": repos}


@router.post("/github/repos")
def create_github_repo(
    body: CreateRepoRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _, token = get_decrypted_token(db, ctx.user.id, "github", settings)
    repo = github_create_repo(
        token,
        name=body.name,
        description=body.description,
        private=body.private,
    )
    log_audit(
        db,
        action="integration.github_repo_created",
        actor=ctx.user,
        target_type="github_repo",
        target_id=repo.get("full_name"),
        ip_address=ctx.ip_address,
        after={"full_name": repo.get("full_name"), "private": repo.get("private")},
    )
    db.commit()
    return {"ok": True, "repo": repo}


@router.get("/github/repos/{owner}/{repo}/branches")
def list_repo_branches(
    owner: str,
    repo: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _, token = get_decrypted_token(db, ctx.user.id, "github", settings)
    return {"branches": github_list_branches(token, owner, repo)}


@router.put("/github/repos/{owner}/{repo}/file")
def push_repo_file(
    owner: str,
    repo: str,
    body: PushFileRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    _, token = get_decrypted_token(db, ctx.user.id, "github", settings)
    result = github_push_file(
        token,
        owner=owner,
        repo=repo,
        path=body.path,
        content=body.content,
        message=body.message,
        branch=body.branch,
    )
    log_audit(
        db,
        action="integration.github_file_pushed",
        actor=ctx.user,
        target_type="github_file",
        target_id=f"{owner}/{repo}:{result.get('path')}",
        ip_address=ctx.ip_address,
        after={"branch": body.branch, "commit_sha": result.get("commit_sha")},
    )
    db.commit()
    return {"ok": True, "file": result}


# --- Deployment Platform AI Actions ---

@router.get("/{provider}/projects")
def list_deploy_projects(
    provider: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    rec, token = get_decrypted_token(db, ctx.user.id, provider, settings)
    projects = deploy_list_projects(rec.provider, token)
    return {"provider": rec.provider, "account": rec.account_label, "projects": projects}


@router.post("/{provider}/deploy")
def trigger_platform_deploy(
    provider: str,
    body: TriggerDeployRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    rec, token = get_decrypted_token(db, ctx.user.id, provider, settings)
    result = deploy_trigger(rec.provider, token, project_id=body.project_id, clear_cache=body.clear_cache)
    log_audit(
        db,
        action="integration.deploy_triggered",
        actor=ctx.user,
        target_type="deployment",
        target_id=f"{rec.provider}:{body.project_id}",
        ip_address=ctx.ip_address,
        after=result,
    )
    db.commit()
    return {"ok": True, "deployment": result}


@router.get("/{provider}/deploys")
def list_platform_deploys(
    provider: str,
    project_id: str = Query(..., min_length=1, max_length=160),
    limit: int = Query(default=10, ge=1, le=30),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    rec, token = get_decrypted_token(db, ctx.user.id, provider, settings)
    deploys = deploy_list_history(rec.provider, token, project_id=project_id, limit=limit)
    return {"provider": rec.provider, "project_id": project_id, "deploys": deploys}
