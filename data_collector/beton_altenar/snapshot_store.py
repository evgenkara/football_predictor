"""Immutable local research snapshot storage for BETON/Altenar."""

from __future__ import annotations

import hashlib
import json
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

        # Historical research evidence is immutable.
        # Never overwrite an existing snapshot.
        if payload_path.exists() or metadata_path.exists():
            raise FileExistsError(
                f"BETON snapshot already exists: {payload_path}"
            )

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
            "sha256": digest,
            "payload_file": payload_path.name,
        }

        try:
            with payload_path.open("xb") as handle:
                handle.write(payload_bytes)

            with metadata_path.open("x", encoding="utf-8") as handle:
                json.dump(
                    metadata,
                    handle,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                handle.write("\n")
        except Exception:
            # Avoid leaving a half-written snapshot pair.
            payload_path.unlink(missing_ok=True)
            metadata_path.unlink(missing_ok=True)
            raise

        return StoredSnapshot(
            payload_path=payload_path,
            metadata_path=metadata_path,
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
