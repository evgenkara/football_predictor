"""Fail-closed audiovisual manifest gate for Content Engine V2 editorial jobs.

Diagnostic eSpeak/stock prototypes and silent renders may be previewed locally,
but cannot enter the staff publication queue.
"""

import hashlib
import json
from pathlib import Path, PurePosixPath

from django.conf import settings


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_editorial_video_publishable(item, render, *, artifact_root=None):
    logical = PurePosixPath(str(render.artifact_path or ""))
    parts = logical.parts
    if (
        len(parts) != 6
        or parts[:3] != ("artifacts", "content", "renders")
        or logical.suffix.lower() != ".mp4"
        or any(part in {"", ".", ".."} for part in parts)
        or not parts[3].isdigit()
        or not parts[4].isdigit()
    ):
        return False
    root = Path(artifact_root or settings.BASE_DIR).resolve()
    video = (root / logical).resolve()
    manifest = (
        root / "artifacts/content/manifests" / parts[3] / parts[4]
        / f"{logical.stem}.json"
    ).resolve()
    if not video.is_relative_to(root) or not manifest.is_relative_to(root):
        return False
    try:
        if not video.is_file() or not manifest.is_file() or manifest.stat().st_size > 128_000:
            return False
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return False
        return (
            data.get("production_eligible") is True
            and data.get("voice_is_fake") is False
            and data.get("voice_backend_class") == "neural_chatterbox"
            and data.get("content_item_id") == item.pk
            and data.get("language") == item.language
            and data.get("final_render_key") == render.render_key
            and data.get("final_video_sha256") == render.artifact_sha256
            and data.get("music_asset", {}).get("usage_approved") is True
            and _sha256(video) == render.artifact_sha256
        )
    except (ValueError, TypeError, OSError, UnicodeError, json.JSONDecodeError):
        return False
