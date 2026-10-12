"""Resolve database asset metadata into a verified pure render bundle."""

import hashlib
from PIL import Image, UnidentifiedImageError

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset
from content_engine.assets.paths import safe_asset_path
from content_engine.models import TeamCrestAsset


class MissingTeamCrest(Exception):
    pass


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verified_crest(asset, *, role, asset_root):
    if asset is None:
        raise MissingTeamCrest(f"Approved READY {role} team crest is missing.")
    if asset.status != TeamCrestAsset.Status.READY or not asset.usage_approved:
        raise MissingTeamCrest(f"Approved READY {role} team crest is missing.")
    try:
        path = safe_asset_path(asset.artifact_path, asset_root=asset_root)
    except ValueError as exc:
        raise MissingTeamCrest(f"{role.title()} team crest path is unsafe.") from exc
    if not path.is_file():
        raise MissingTeamCrest(f"{role.title()} team crest file is missing.")
    try:
        if _sha256(path) != asset.artifact_sha256:
            raise MissingTeamCrest(f"{role.title()} team crest hash verification failed.")
        with Image.open(path) as image:
            image.verify()
            if (
                image.format != "PNG"
                or image.mode != "RGBA"
                or image.size != (asset.width, asset.height)
            ):
                raise MissingTeamCrest(f"{role.title()} team crest metadata is invalid.")
    except (UnidentifiedImageError, OSError) as exc:
        raise MissingTeamCrest(f"{role.title()} team crest cannot be decoded.") from exc
    return RenderCrestAsset(path=path, sha256=asset.artifact_sha256)


def resolve_team_crests(*, home_team_id, away_team_id, asset_root=None):
    if not isinstance(home_team_id, int) or not isinstance(away_team_id, int):
        raise MissingTeamCrest("Canonical home and away team IDs are required.")
    assets = {
        asset.team_id: asset
        for asset in TeamCrestAsset.objects.filter(
            team_id__in=(home_team_id, away_team_id)
        )
    }
    return RenderAssetBundle(
        home_crest=_verified_crest(
            assets.get(home_team_id), role="home", asset_root=asset_root
        ),
        away_crest=_verified_crest(
            assets.get(away_team_id), role="away", asset_root=asset_root
        ),
    )


def resolve_team_crest_set(team_ids, *, asset_root=None):
    """Resolve a bounded canonical team set with one metadata query."""

    normalized = tuple(dict.fromkeys(team_ids))
    if (
        not normalized
        or len(normalized) > 80
        or any(
            isinstance(team_id, bool)
            or not isinstance(team_id, int)
            or team_id <= 0
            for team_id in normalized
        )
    ):
        raise MissingTeamCrest("One to eighty canonical team IDs are required.")
    assets = {
        asset.team_id: asset
        for asset in TeamCrestAsset.objects.filter(team_id__in=normalized)
    }
    verified = tuple(
        (
            team_id,
            _verified_crest(
                assets.get(team_id),
                role=f"team {team_id}",
                asset_root=asset_root,
            ),
        )
        for team_id in normalized
    )
    first = verified[0][1]
    second = verified[1][1] if len(verified) > 1 else first
    return RenderAssetBundle(first, second, verified)


def verified_team_crest_ids(team_ids, *, asset_root=None):
    """Return IDs whose approved crest files pass the production checks."""

    normalized = tuple(dict.fromkeys(team_ids))
    if len(normalized) > 100:
        raise MissingTeamCrest("Crest eligibility checks must remain bounded.")
    assets = {
        asset.team_id: asset
        for asset in TeamCrestAsset.objects.filter(team_id__in=normalized)
    }
    verified = set()
    for team_id in normalized:
        try:
            _verified_crest(
                assets.get(team_id),
                role=f"team {team_id}",
                asset_root=asset_root,
            )
        except MissingTeamCrest:
            continue
        verified.add(team_id)
    return frozenset(verified)
