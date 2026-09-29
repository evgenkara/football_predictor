"""Canonical identity result adapters; matching remains below this boundary."""

from __future__ import annotations

from typing import Any

from .domain import IdentityClass, IdentityResolution


def direct_identity(
    canonical_fixture_id: int | str,
    provider_fixture_id: str | None,
    *,
    method: str = "EXISTING_FOREIGN_KEY",
) -> IdentityResolution:
    return IdentityResolution(
        canonical_fixture_id=canonical_fixture_id,
        provider_fixture_id=provider_fixture_id,
        classification=IdentityClass.SAFE,
        confidence=1.0,
        method=method,
        evidence={"source": "persisted canonical relationship"},
    )


def from_beton_safe_resolution(result: Any) -> IdentityResolution:
    """Adapt the existing BETON safe resolver without adding another matcher."""
    classification_value = str(getattr(result, "classification", ""))
    safe = classification_value.endswith("MATCHED_HIGH_CONFIDENCE")
    ambiguous = "AMBIGUOUS" in classification_value
    classification = (
        IdentityClass.SAFE if safe
        else IdentityClass.AMBIGUOUS if ambiguous
        else IdentityClass.UNMATCHED
    )
    return IdentityResolution(
        canonical_fixture_id=getattr(result, "api_match_id", None),
        provider_fixture_id=str(getattr(result, "source_event_id", "")) or None,
        classification=classification,
        confidence=1.0 if safe else None,
        method=str(getattr(result, "resolution_stage", "BETON_SAFE_RESOLUTION")),
        evidence={
            "safe_rule": getattr(result, "safe_rule", None),
            "provenance": getattr(result, "provenance", ""),
        },
    )
