"""Provider-neutral local access to exact pinned artifact bytes."""

from pathlib import Path

from content_engine.delivery.errors import AdapterPermanentError
from content_engine.delivery.staging import PinnedMedia


class LocalArtifactReader:
    """Read only below an explicitly supplied artifact root and verify CP-001 hash."""

    def __init__(self, root: Path):
        self._root = Path(root).resolve()

    def __call__(self, pin: PinnedMedia) -> bytes:
        content = None
        try:
            path = (self._root / pin.artifact_path).resolve()
            if path.is_relative_to(self._root):
                content = path.read_bytes()
        except OSError:
            pass
        if content is None:
            raise AdapterPermanentError("Pinned artifact is unavailable within its governed root.")
        pin.verify(content)
        return content
