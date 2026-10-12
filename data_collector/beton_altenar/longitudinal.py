"""Offline longitudinal analysis helpers for BETON/Altenar snapshots."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class HistoricalSnapshot:
    payload_path: Path
    metadata_path: Path
    captured_at: datetime
    local_date: date
    scope: str
    culture: str
    sha256: str
    event_count: int
    market_count: int
    odd_count: int
    payload: dict[str, Any]

    @property
    def identity(self) -> tuple[str, str]:
        return self.local_date.isoformat(), self.sha256


def _parse_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("captured_at must be timezone-aware")
    return parsed


def load_snapshot(metadata_path: str | Path) -> HistoricalSnapshot:
    metadata_path = Path(metadata_path)

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))

    payload_name = metadata.get("payload_file")
    if not payload_name:
        raise ValueError(
            f"Snapshot metadata missing payload_file: {metadata_path}"
        )

    payload_path = metadata_path.with_name(str(payload_name))

    if not payload_path.exists():
        raise FileNotFoundError(
            f"Snapshot payload not found: {payload_path}"
        )

    payload_bytes = payload_path.read_bytes()
    actual_sha = hashlib.sha256(payload_bytes).hexdigest()
    expected_sha = str(metadata.get("sha256") or "")

    if actual_sha != expected_sha:
        raise ValueError(
            f"Snapshot SHA256 mismatch: {payload_path}; "
            f"expected={expected_sha} actual={actual_sha}"
        )

    payload = json.loads(payload_bytes.decode("utf-8"))

    if not isinstance(payload, dict):
        raise ValueError(
            f"Snapshot payload must be a JSON object: {payload_path}"
        )

    return HistoricalSnapshot(
        payload_path=payload_path,
        metadata_path=metadata_path,
        captured_at=_parse_datetime(str(metadata["captured_at"])),
        local_date=date.fromisoformat(str(metadata["local_date"])),
        scope=str(metadata["scope"]),
        culture=str(metadata["culture"]),
        sha256=expected_sha,
        event_count=int(metadata["event_count"]),
        market_count=int(metadata["market_count"]),
        odd_count=int(metadata["odd_count"]),
        payload=payload,
    )


def discover_snapshots(
    root: str | Path = "cache/beton_altenar/history",
) -> tuple[HistoricalSnapshot, ...]:
    root = Path(root)

    if not root.exists():
        return ()

    snapshots = [
        load_snapshot(path)
        for path in sorted(root.rglob("*.meta.json"))
    ]

    return tuple(
        sorted(
            snapshots,
            key=lambda item: (
                item.captured_at,
                str(item.metadata_path),
            ),
        )
    )


def duplicate_groups(
    snapshots: tuple[HistoricalSnapshot, ...],
) -> dict[str, tuple[HistoricalSnapshot, ...]]:
    grouped: dict[str, list[HistoricalSnapshot]] = {}

    for snapshot in snapshots:
        grouped.setdefault(snapshot.sha256, []).append(snapshot)

    return {
        sha256: tuple(items)
        for sha256, items in grouped.items()
        if len(items) > 1
    }


def history_summary(
    snapshots: tuple[HistoricalSnapshot, ...],
) -> dict[str, int]:
    return {
        "snapshots": len(snapshots),
        "distinct_dates": len(
            {snapshot.local_date for snapshot in snapshots}
        ),
        "distinct_payloads": len(
            {snapshot.sha256 for snapshot in snapshots}
        ),
        "events_observed": sum(
            snapshot.event_count for snapshot in snapshots
        ),
        "markets_observed": sum(
            snapshot.market_count for snapshot in snapshots
        ),
        "odds_observed": sum(
            snapshot.odd_count for snapshot in snapshots
        ),
    }
