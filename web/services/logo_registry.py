import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse


REGISTRY_PATH = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "team_logo_registry.json"
)
PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class TeamLogoAsset:
    team_id: int
    identity_provider: str
    provider_id: str
    source_provider: str
    source_url: str
    identity_verified: bool
    last_checked_at: str
    asset_status: str
    usage_permission: str
    license: str
    license_url: str
    public_url: str
    local_asset_path: str
    sha256: str
    format: str
    storage: str


def _is_public_url(value):
    if value.startswith(("/static/", "/media/")):
        return True

    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _parse_entry(value):
    try:
        return TeamLogoAsset(
            team_id=int(value["team_id"]),
            identity_provider=str(value["identity_provider"]),
            provider_id=str(value["provider_id"]),
            source_provider=str(value["source_provider"]),
            source_url=str(value["source_url"]),
            identity_verified=value["identity_verified"] is True,
            last_checked_at=str(value["last_checked_at"]),
            asset_status=str(value["asset_status"]),
            usage_permission=str(value["usage_permission"]),
            license=str(value.get("license") or ""),
            license_url=str(value.get("license_url") or ""),
            public_url=str(value["public_url"]),
            local_asset_path=str(value.get("local_asset_path") or ""),
            sha256=str(value.get("sha256") or ""),
            format=str(value.get("format") or ""),
            storage=str(value.get("storage") or ""),
        )
    except (KeyError, TypeError, ValueError):
        return None


def load_team_logo_registry(path=REGISTRY_PATH):
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}

    registry = {}

    for value in values:
        entry = _parse_entry(value)
        if entry is not None:
            registry[entry.team_id] = entry

    return registry


TEAM_LOGO_REGISTRY = load_team_logo_registry()


@lru_cache(maxsize=512)
def _asset_matches_hash(path, expected_sha256):
    if not expected_sha256:
        return False

    digest = hashlib.sha256()

    try:
        with path.open("rb") as asset:
            for chunk in iter(lambda: asset.read(65536), b""):
                digest.update(chunk)
    except OSError:
        return False

    return digest.hexdigest() == expected_sha256


def verified_logo_asset(
    *,
    team_id,
    provider_id,
    registry=TEAM_LOGO_REGISTRY,
    project_root=PROJECT_ROOT,
):
    try:
        team_id = int(team_id)
    except (TypeError, ValueError):
        return None

    provider_id = str(provider_id or "").strip()
    entry = registry.get(team_id)

    if not entry:
        return None

    if (
        entry.identity_provider != "api_football"
        or entry.provider_id != provider_id
        or not entry.identity_verified
        or entry.asset_status != "verified"
        or entry.usage_permission != "permitted"
        or not _is_public_url(entry.public_url)
    ):
        return None

    if entry.storage == "release_static":
        if not entry.local_asset_path:
            return None

        asset_path = (project_root / entry.local_asset_path).resolve()

        try:
            asset_path.relative_to(project_root.resolve())
        except ValueError:
            return None

        if not (
            asset_path.is_file()
            and _asset_matches_hash(asset_path, entry.sha256)
        ):
            return None

    return entry
