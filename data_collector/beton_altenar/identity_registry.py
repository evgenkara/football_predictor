"""Evidence-backed, fail-closed BETON identity registries.

The registry is deliberately provider-neutral on the canonical side and uses
JSON persistence rather than Django models.  This keeps research evidence
portable and avoids coupling production prediction code to BETON structures.
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable


class RegistryState(StrEnum):
    PROPOSED = "PROPOSED"
    VERIFIED = "VERIFIED"
    REJECTED = "REJECTED"
    CONFLICT = "CONFLICT"


@dataclass(frozen=True)
class VerificationPolicy:
    minimum_support: int = 3
    minimum_distinct_fixtures: int = 3
    minimum_distinct_opponents: int = 2
    require_competition_compatibility: bool = True
    maximum_conflicts: int = 0


@dataclass
class IdentityRelation:
    provider_id: str
    canonical_id: str
    state: RegistryState = RegistryState.PROPOSED
    support_count: int = 0
    conflict_count: int = 0
    first_seen: str | None = None
    last_seen: str | None = None
    supporting_fixture_ids: set[str] = field(default_factory=set)
    competitions: set[str] = field(default_factory=set)
    opponents: set[str] = field(default_factory=set)
    evidence_summary: list[str] = field(default_factory=list)
    verification_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        row = asdict(self)
        row["state"] = self.state.value
        for key in ("supporting_fixture_ids", "competitions", "opponents"):
            row[key] = sorted(row[key])
        row["evidence_summary"] = sorted(set(row["evidence_summary"]))
        return row

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "IdentityRelation":
        values = dict(row)
        values["state"] = RegistryState(values["state"])
        for key in ("supporting_fixture_ids", "competitions", "opponents"):
            values[key] = set(values.get(key) or [])
        values["evidence_summary"] = list(values.get("evidence_summary") or [])
        return cls(**values)


class EvidenceRegistry:
    """One-to-one provider mapping with explicit conflicts and promotion."""

    SCHEMA_VERSION = "beton_identity_registry_v1"

    def __init__(self, kind: str, policy: VerificationPolicy | None = None):
        if kind not in {"team", "competition", "event"}:
            raise ValueError("registry kind must be team, competition, or event")
        self.kind = kind
        self.policy = policy or VerificationPolicy()
        self.relations: dict[tuple[str, str], IdentityRelation] = {}

    @staticmethod
    def _timestamp(value: datetime) -> str:
        if value.tzinfo is None:
            raise ValueError("evidence timestamp must be timezone-aware")
        return value.astimezone(timezone.utc).isoformat()

    def observe(
        self,
        provider_id: str,
        canonical_id: str,
        *,
        seen_at: datetime,
        fixture_id: str,
        opponent_id: str | None = None,
        competition_id: str | None = None,
        competition_compatible: bool = True,
        evidence: str,
    ) -> IdentityRelation:
        provider_id, canonical_id = str(provider_id), str(canonical_id)
        key = provider_id, canonical_id
        row = self.relations.setdefault(key, IdentityRelation(*key))
        timestamp = self._timestamp(seen_at)
        row.support_count += 1
        row.first_seen = min(filter(None, (row.first_seen, timestamp)), default=timestamp)
        row.last_seen = max(filter(None, (row.last_seen, timestamp)), default=timestamp)
        row.supporting_fixture_ids.add(str(fixture_id))
        if opponent_id is not None:
            row.opponents.add(str(opponent_id))
        if competition_id is not None:
            row.competitions.add(str(competition_id))
        row.evidence_summary.append(str(evidence))

        competing = [
            other for other in self.relations.values()
            if other.provider_id == provider_id and other.canonical_id != canonical_id
            and other.state != RegistryState.REJECTED
        ]
        if competing or not competition_compatible:
            row.conflict_count += 1
            row.state = RegistryState.CONFLICT
            row.verification_reason = (
                "PROVIDER_ID_HAS_MULTIPLE_CANONICAL_TARGETS"
                if competing else "COMPETITION_INCOMPATIBLE"
            )
            for other in competing:
                other.conflict_count += 1
                other.state = RegistryState.CONFLICT
                other.verification_reason = "PROVIDER_ID_HAS_MULTIPLE_CANONICAL_TARGETS"
            return row

        self._promote(row)
        return row

    def _promote(self, row: IdentityRelation) -> None:
        policy = self.policy
        if row.state in {RegistryState.REJECTED, RegistryState.CONFLICT}:
            return
        if (
            row.support_count >= policy.minimum_support
            and len(row.supporting_fixture_ids) >= policy.minimum_distinct_fixtures
            and len(row.opponents) >= policy.minimum_distinct_opponents
            and row.conflict_count <= policy.maximum_conflicts
        ):
            row.state = RegistryState.VERIFIED
            row.verification_reason = (
                "STRICT_LONGITUDINAL_POLICY:REPEATED_FIXTURES_DIFFERENT_OPPONENTS_ZERO_CONFLICTS"
            )
        else:
            row.state = RegistryState.PROPOSED
            row.verification_reason = "INSUFFICIENT_LONGITUDINAL_SUPPORT"

    def reject(self, provider_id: str, canonical_id: str, reason: str) -> None:
        row = self.relations[(str(provider_id), str(canonical_id))]
        row.state = RegistryState.REJECTED
        row.verification_reason = reason

    def verified_target(self, provider_id: str) -> str | None:
        rows = [
            row for row in self.relations.values()
            if row.provider_id == str(provider_id) and row.state == RegistryState.VERIFIED
        ]
        return rows[0].canonical_id if len(rows) == 1 else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.SCHEMA_VERSION,
            "kind": self.kind,
            "policy": asdict(self.policy),
            "relations": [
                self.relations[key].to_dict() for key in sorted(self.relations)
            ],
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "EvidenceRegistry":
        if payload.get("schema_version") != cls.SCHEMA_VERSION:
            raise ValueError("unsupported identity registry schema")
        registry = cls(payload["kind"], VerificationPolicy(**payload["policy"]))
        for value in payload.get("relations") or []:
            row = IdentityRelation.from_dict(value)
            registry.relations[(row.provider_id, row.canonical_id)] = row
        return registry

    def save(self, path: str | Path) -> None:
        """Atomically replace the current registry snapshot; evidence files are separate."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (json.dumps(self.to_dict(), ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
        handle = tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, delete=False)
        try:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            handle.close()
        Path(handle.name).replace(path)

    @classmethod
    def load(cls, path: str | Path) -> "EvidenceRegistry":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def counts(self) -> dict[str, int]:
        result = {state.value: 0 for state in RegistryState}
        for row in self.relations.values():
            result[row.state.value] += 1
        return result


def registry_rows(registry: EvidenceRegistry) -> Iterable[IdentityRelation]:
    return (registry.relations[key] for key in sorted(registry.relations))
