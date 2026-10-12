from __future__ import annotations

import hashlib
from pathlib import Path


VERSIONED_SUFFIXES = {
    ".css",
    ".gif",
    ".jpeg",
    ".jpg",
    ".js",
    ".png",
    ".svg",
    ".webp",
    ".woff",
    ".woff2",
}


# Team crests are content-addressed registry/media assets. They must not make
# every frontend CSS/JS URL change as logo coverage grows.
EXCLUDED_DIRECTORIES = {
    "team-logos",
}


def static_tree_version(root: Path) -> str:
    """Return a deterministic version for public web assets."""
    digest = hashlib.sha256()

    if not root.exists():
        return "1"

    files = sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in VERSIONED_SUFFIXES
        and not (
            set(path.relative_to(root).parts)
            & EXCLUDED_DIRECTORIES
        )
    )

    for path in files:
        digest.update(path.relative_to(root).as_posix().encode())

        with path.open("rb") as asset:
            for chunk in iter(lambda: asset.read(64 * 1024), b""):
                digest.update(chunk)

    return digest.hexdigest()[:12] if files else "1"
