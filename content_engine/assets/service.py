"""Explicit, local-only registration of normalized canonical team crests."""

import hashlib
import os
from pathlib import Path
import tempfile

from django.db import transaction

from content_engine.assets.paths import content_asset_root, safe_asset_path
from content_engine.assets.validation import CrestImageError, normalize_crest_image
from content_engine.models import TeamCrestAsset
from football.models import Team


class CrestIngestionError(Exception):
    pass


class CrestReplacementRequired(CrestIngestionError):
    pass


def register_team_crest(
    *,
    team,
    source_path,
    source_name,
    source_reference="",
    usage_approved=False,
    asset_root=None,
    replace=False,
):
    if not isinstance(team, Team) or team.pk is None:
        raise CrestIngestionError("A persisted canonical Team is required.")
    if not isinstance(source_name, str) or not source_name.strip():
        raise CrestIngestionError("source_name must be non-empty text.")
    try:
        normalized = normalize_crest_image(source_path)
    except CrestImageError as exc:
        raise CrestIngestionError(str(exc)) from exc
    digest = hashlib.sha256(normalized.png_bytes).hexdigest()
    logical_path = Path("team-crests") / str(team.pk) / f"{digest}.png"
    target = safe_asset_path(logical_path, asset_root=asset_root)

    with transaction.atomic():
        existing = TeamCrestAsset.objects.select_for_update().filter(team_id=team.pk).first()
        if existing is not None and existing.artifact_sha256 == digest:
            return existing
        if existing is not None and not replace:
            raise CrestReplacementRequired(
                "A different crest is already registered; pass replace=True explicitly."
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            root = content_asset_root(asset_root)
            with tempfile.NamedTemporaryFile(dir=root, suffix=".png", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(normalized.png_bytes)
            try:
                os.replace(temporary, target)
            finally:
                if temporary.exists():
                    temporary.unlink()

        values = {
            "status": TeamCrestAsset.Status.READY,
            "artifact_path": logical_path.as_posix(),
            "artifact_sha256": digest,
            "mime_type": "image/png",
            "width": normalized.width,
            "height": normalized.height,
            "source_name": source_name.strip(),
            "source_reference": str(source_reference).strip(),
            "usage_approved": bool(usage_approved),
        }
        if existing is None:
            return TeamCrestAsset.objects.create(team=team, **values)
        for field, value in values.items():
            setattr(existing, field, value)
        existing.save()
        return existing
