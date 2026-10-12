from __future__ import annotations

import gzip
import hashlib
import os
import re
import tempfile
from pathlib import Path

from django.conf import settings


STORAGE_VERSION = "gzip_file_v1"


def raw_root() -> Path:
    configured = (
        getattr(
            settings,
            "PROVIDER_RAW_ROOT",
            "",
        )
        or os.environ.get(
            "PROVIDER_RAW_ROOT",
            "",
        )
        or "/data/magicscore/provider_raw"
    )

    return Path(configured).expanduser().resolve()


def _safe(value: str) -> str:
    value = str(value or "").strip()

    value = re.sub(
        r"[^A-Za-z0-9._-]+",
        "_",
        value,
    )

    value = value.strip("._-")

    return value or "unknown"


def build_html_ref(
    provider_slug: str,
    external_match_id: str,
    content_sha256: str,
) -> str:
    parts = (
        external_match_id
        or ""
    ).split(":")

    competition = (
        _safe(parts[0])
        if parts
        else "unknown"
    )

    year = (
        _safe(parts[1])
        if len(parts) >= 2
        else "unknown"
    )

    route = (
        _safe("_".join(parts[2:]))
        if len(parts) >= 3
        else _safe(external_match_id)
    )

    return str(
        Path(
            _safe(provider_slug),
            year,
            competition,
            route,
            f"{content_sha256}.html.gz",
        )
    )


def resolve_ref(
    payload_ref: str,
) -> Path:
    if not payload_ref:
        raise ValueError(
            "Empty payload_ref"
        )

    relative = Path(payload_ref)

    if relative.is_absolute():
        raise ValueError(
            "payload_ref must be relative"
        )

    root = raw_root()
    path = (
        root
        / relative
    ).resolve()

    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ValueError(
            "payload_ref escapes PROVIDER_RAW_ROOT"
        ) from exc

    return path


def store_html_gzip(
    *,
    provider_slug: str,
    external_match_id: str,
    raw: bytes,
    content_sha256: str | None = None,
) -> tuple[str, int]:
    actual_sha = hashlib.sha256(
        raw
    ).hexdigest()

    if (
        content_sha256
        and actual_sha != content_sha256
    ):
        raise ValueError(
            "Raw SHA256 mismatch: "
            f"expected={content_sha256} "
            f"actual={actual_sha}"
        )

    payload_ref = build_html_ref(
        provider_slug,
        external_match_id,
        actual_sha,
    )

    path = resolve_ref(
        payload_ref
    )

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    # Content-addressed. Existing identical blob
    # does not need to be rewritten.
    if path.exists():
        return (
            payload_ref,
            path.stat().st_size,
        )

    compressed = gzip.compress(
        raw,
        compresslevel=6,
        mtime=0,
    )

    fd, tmp_name = tempfile.mkstemp(
        prefix=".raw-",
        suffix=".tmp",
        dir=path.parent,
    )

    try:
        with os.fdopen(
            fd,
            "wb",
        ) as fh:
            fh.write(
                compressed
            )
            fh.flush()
            os.fsync(
                fh.fileno()
            )

        os.chmod(
            tmp_name,
            0o640,
        )

        os.replace(
            tmp_name,
            path,
        )

    except Exception:
        try:
            os.unlink(
                tmp_name
            )
        except FileNotFoundError:
            pass

        raise

    return (
        payload_ref,
        len(compressed),
    )


def load_raw_bytes(
    payload_ref: str,
) -> bytes:
    path = resolve_ref(
        payload_ref
    )

    with gzip.open(
        path,
        "rb",
    ) as fh:
        return fh.read()


def verify_raw_bytes(
    raw: bytes,
    content_sha256: str,
) -> None:
    actual = hashlib.sha256(
        raw
    ).hexdigest()

    if actual != content_sha256:
        raise ValueError(
            "Stored payload SHA256 mismatch: "
            f"expected={content_sha256} "
            f"actual={actual}"
        )


def _charset_from_headers(
    headers: dict,
) -> str:
    content_type = ""

    for key, value in (
        headers or {}
    ).items():
        if str(key).lower() == "content-type":
            content_type = str(
                value
            )
            break

    match = re.search(
        r"charset=([A-Za-z0-9._-]+)",
        content_type,
        re.I,
    )

    if match:
        return match.group(1)

    return "utf-8"


def load_snapshot_html(
    snapshot,
    *,
    verify: bool = True,
) -> str:
    """
    Backward compatible:

    old snapshots:
        payload["html"]

    new snapshots:
        payload_ref -> .html.gz
    """
    payload = (
        snapshot.payload
        or {}
    )

    embedded = payload.get(
        "html"
    )

    if embedded:
        return embedded

    if not snapshot.payload_ref:
        raise ValueError(
            f"Snapshot {snapshot.id} "
            "has neither embedded HTML "
            "nor payload_ref"
        )

    raw = load_raw_bytes(
        snapshot.payload_ref
    )

    if (
        verify
        and snapshot.content_sha256
    ):
        verify_raw_bytes(
            raw,
            snapshot.content_sha256,
        )

    charset = _charset_from_headers(
        snapshot.response_headers
        or {}
    )

    return raw.decode(
        charset,
        errors="replace",
    )
