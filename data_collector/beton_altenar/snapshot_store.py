"""Immutable local research snapshot storage for BETON/Altenar."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class StoredSnapshot:
    payload_path: Path
    metadata_path: Path
    sha256: str
    captured_at: datetime
    local_date: date
    scope: str
    api_context_path: Path | None = None
    api_context_sha256: str | None = None


class BetonSnapshotStore:
    """Store immutable BETON research snapshots outside the database."""

    def __init__(
        self,
        root: str | Path = "cache/beton_altenar/history",
    ) -> None:
        self.root = Path(root)

    @staticmethod
    def _validate_scope(scope: str) -> str:
        scope = scope.strip()
        if not scope:
            raise ValueError("Snapshot scope must not be empty")

        safe = scope.replace(":", "-")
        if any(part in safe for part in ("/", "\\", "..")):
            raise ValueError(f"Unsafe snapshot scope: {scope!r}")
        return safe

    @staticmethod
    def _utc(value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("captured_at must be timezone-aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _payload_bytes(payload: dict[str, Any]) -> bytes:
        if not isinstance(payload, dict):
            raise TypeError("BETON snapshot payload must be a dict")

        # Hash exactly the bytes that are written to disk.
        text = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return (text + "\n").encode("utf-8")

    @staticmethod
    def _event_timing(payload: dict[str, Any], captured_at: datetime) -> list[dict[str, Any]]:
        """Freeze exact kickoff distance without interpreting scheduler labels."""
        result = []
        rows = payload.get("events") if isinstance(payload.get("events"), list) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_kickoff = row.get("startDate")
            seconds = None
            try:
                kickoff = datetime.fromisoformat(str(raw_kickoff).replace("Z", "+00:00"))
                if kickoff.tzinfo is not None:
                    seconds = int((kickoff.astimezone(timezone.utc) - captured_at).total_seconds())
            except (TypeError, ValueError):
                pass
            result.append({
                "event_id": str(row["id"]) if row.get("id") is not None else None,
                "kickoff": raw_kickoff,
                "seconds_to_kickoff": seconds,
            })
        return result

    def store(
        self,
        payload: dict[str, Any],
        *,
        captured_at: datetime,
        local_date: date,
        scope: str,
        culture: str,
        timezone_name: str,
        http_status: int,
        request_params: dict[str, Any],
        endpoint_type: str,
        api_context: dict[str, Any] | None = None,
    ) -> StoredSnapshot:
        captured_utc = self._utc(captured_at)
        safe_scope = self._validate_scope(scope)

        payload_bytes = self._payload_bytes(payload)
        digest = hashlib.sha256(payload_bytes).hexdigest()

        directory = (
            self.root
            / f"{captured_utc.year:04d}"
            / f"{captured_utc.month:02d}"
        )
        directory.mkdir(parents=True, exist_ok=True)

        stamp = captured_utc.strftime("%Y%m%dT%H%M%S%fZ")
        stem = f"{stamp}_{safe_scope}"

        payload_path = directory / f"{stem}.json"
        metadata_path = directory / f"{stem}.meta.json"
        api_context_path = directory / f"{stem}.api_context.json"

        # Historical research evidence is immutable.
        # Never overwrite an existing snapshot.
        if payload_path.exists() or metadata_path.exists() or api_context_path.exists():
            raise FileExistsError(
                f"BETON snapshot already exists: {payload_path}"
            )

        context_digest = None
        context_bytes = None
        if api_context is not None:
            from .api_context import SCHEMA_VERSION, manifest_sha256

            api_context = dict(api_context)
            manifest_at = datetime.fromisoformat(str(api_context["manifest_captured_at"]))
            api_context.update({
                "beton_snapshot_captured_at": captured_utc.isoformat(),
                "capture_delta_seconds": (
                    captured_utc - manifest_at.astimezone(timezone.utc)
                ).total_seconds(),
                "beton_snapshot_sha256": digest,
                "beton_snapshot_filename": payload_path.name,
            })
            context_digest = manifest_sha256(api_context)
            api_context["manifest_sha256"] = context_digest
            context_bytes = (json.dumps(
                api_context, ensure_ascii=False, indent=2, sort_keys=True,
            ) + "\n").encode("utf-8")

        metadata = {
            "schema_version": 1,
            "source": "beton",
            "provider": "altenar",
            "captured_at": captured_utc.isoformat(),
            "local_date": local_date.isoformat(),
            "scope": scope,
            "culture": culture,
            "timezone": timezone_name,
            "http_status": int(http_status),
            "endpoint_type": endpoint_type,
            "request_params": request_params,
            "event_count": len(payload.get("events") or []),
            "market_count": len(payload.get("markets") or []),
            "odd_count": len(payload.get("odds") or []),
            "event_timing": self._event_timing(payload, captured_utc),
            "sha256": digest,
            "payload_file": payload_path.name,
        }
        if api_context is not None:
            metadata.update({
                "api_context_filename": api_context_path.name,
                "api_context_sha256": context_digest,
                "api_context_schema_version": SCHEMA_VERSION,
            })

        metadata_bytes = (json.dumps(
            metadata, ensure_ascii=False, indent=2, sort_keys=True,
        ) + "\n").encode("utf-8")

        def stage(data: bytes) -> Path:
            handle = tempfile.NamedTemporaryFile(
                mode="wb", dir=directory, prefix=f".{stem}.", delete=False,
            )
            try:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            finally:
                handle.close()
            return Path(handle.name)

        staged: list[Path] = []
        published: list[Path] = []
        try:
            payload_temp = stage(payload_bytes)
            staged.append(payload_temp)
            context_temp = None
            if context_bytes is not None:
                context_temp = stage(context_bytes)
                staged.append(context_temp)
            metadata_temp = stage(metadata_bytes)
            staged.append(metadata_temp)
            for source, destination in (
                (payload_temp, payload_path),
                (context_temp, api_context_path),
                (metadata_temp, metadata_path),
            ):
                if source is not None:
                    # Atomic no-clobber publication.  Unlike os.replace, the
                    # hard-link operation fails if a competing immutable path
                    # already exists, so a race can never overwrite evidence.
                    os.link(source, destination)
                    published.append(destination)
                    source.unlink()
                    staged.remove(source)
        except Exception:
            for path in staged:
                path.unlink(missing_ok=True)
            for path in published:
                path.unlink(missing_ok=True)
            raise

        return StoredSnapshot(
            payload_path=payload_path,
            metadata_path=metadata_path,
            api_context_path=api_context_path if api_context is not None else None,
            api_context_sha256=context_digest,
            sha256=digest,
            captured_at=captured_utc,
            local_date=local_date,
            scope=scope,
        )

    @staticmethod
    def verify(snapshot: StoredSnapshot) -> bool:
        payload_bytes = snapshot.payload_path.read_bytes()
        actual = hashlib.sha256(payload_bytes).hexdigest()
        return actual == snapshot.sha256
