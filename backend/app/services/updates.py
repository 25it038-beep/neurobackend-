"""Desktop update manifest & semver resolution service."""
import re
from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models.entities import AppRelease
from app.services.storage import presign_download_url

_SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")


def parse_semver(version: str) -> Optional[tuple[int, int, int, str]]:
    m = _SEMVER.match((version or "").strip().lstrip("v"))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4) or ""


def is_newer(candidate: str, current: str) -> bool:
    c = parse_semver(candidate)
    cur = parse_semver(current)
    if not c or not cur:
        return False
    if c[:3] != cur[:3]:
        return c[:3] > cur[:3]
    # Stable beats prerelease of same version
    if not c[3] and cur[3]:
        return True
    if c[3] and not cur[3]:
        return False
    return c[3] > cur[3]


def check_for_update(
    db: Session,
    *,
    current_version: str,
    channel: str = "stable",
    platform: str = "win32",
    arch: str = "x64",
    settings: Settings,
) -> dict:
    clean_channel = "beta" if channel == "beta" else "stable"
    allowed_channels = ["stable", "beta"] if clean_channel == "beta" else ["stable"]

    releases = db.scalars(
        select(AppRelease).where(
            AppRelease.is_published.is_(True),
            AppRelease.channel.in_(allowed_channels),
            AppRelease.platform == platform,
            AppRelease.arch == arch,
        )
    ).all()

    best: Optional[AppRelease] = None
    for rel in releases:
        if parse_semver(rel.version) is None:
            continue
        if best is None or is_newer(rel.version, best.version):
            best = rel

    if not best or not is_newer(best.version, current_version):
        return {
            "update_available": False,
            "current_version": current_version,
            "channel": clean_channel,
        }

    mandatory = bool(best.mandatory)
    if best.min_supported_version and is_newer(best.min_supported_version, current_version):
        mandatory = True

    download_url = presign_download_url(settings, best.object_key, best.download_url)
    return {
        "update_available": True,
        "current_version": current_version,
        "latest_version": best.version,
        "channel": best.channel,
        "platform": best.platform,
        "arch": best.arch,
        "file_name": best.file_name,
        "file_size": int(best.file_size),
        "sha256": best.sha256,
        "authenticode_signed": bool(best.authenticode_signed),
        "authenticode_thumbprint": best.authenticode_thumbprint,
        "mandatory": mandatory,
        "min_supported_version": best.min_supported_version,
        "release_notes": best.release_notes,
        "download_url": download_url,
        "published_at": best.published_at,
    }
