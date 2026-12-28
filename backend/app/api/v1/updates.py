"""Desktop application update check endpoints."""
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.services.updates import check_for_update

router = APIRouter(prefix="/updates", tags=["updates"])


@router.get("/check")
def check_updates(
    version: str = Query(default="2.0.0", min_length=5, max_length=32),
    channel: str = Query(default="stable", pattern="^(stable|beta)$"),
    platform: str = Query(default="win32", pattern="^(win32)$"),
    arch: str = Query(default="x64", pattern="^(x64|arm64)$"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    return check_for_update(
        db,
        current_version=version,
        channel=channel,
        platform=platform,
        arch=arch,
        settings=settings,
    )
