"""Cross-snapshot team identity evidence for BETON/Altenar research."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Iterable

from .longitudinal import HistoricalSnapshot
from .matcher import FixtureMatchResult, MatchClassification
from .team_resolution import compare_team_names


_DIRECT_TEAM_EVIDENCE_RULES = frozenset({
    "DIACRITIC_ONLY",
    "CLUB_DESIGNATOR_VARIANT",
    "WOMEN_LABEL_EQUIVALENCE",
    "YOUTH_LABEL_EQUIVALENCE",
})


class TeamEvidenceType(StrEnum):
    SAFE_MAPPING = "SAFE_MAPPING"
    PROPOSED_ALIAS = "PROPOSED_ALIAS"


@dataclass(frozen=True)
class TeamMappingObservation:
    beton_competitor_id: str
    api_team_id: str
    evidence_type: TeamEvidenceType
    fixture_key: str
    local_date: date
    snapshot_sha256: str
    captured_at: datetime
    beton_name: str | None = None
    api_name: str | None = None
    beton_event_id: str | None = None
    api_fixture_id: str | None = None


def safe_mapping_observations(
    snapshot: HistoricalSnapshot,
    results: Iterable[FixtureMatchResult],
) -> list[TeamMappingObservation]:
    """Extract strict team-level identity evidence from safe fixture matches.

    Fixture identity is not sufficient by itself to establish both team IDs.
    Each side must independently have exact normalized identity or a generic,
    structurally safe lexical transformation.
    """

    observations: list[TeamMappingObservation] = []

    direct_safe_rules = {
        "DIACRITIC_ONLY",
        "CLUB_DESIGNATOR_VARIANT",
        "WOMEN_LABEL_EQUIVALENCE",
        "YOUTH_LABEL_EQUIVALENCE",
    }

    for result in results:
        if (
            result.classification
            != MatchClassification.MATCHED_HIGH_CONFIDENCE
            or result.fixture is None
        ):
            continue

        event = result.event
        fixture = result.fixture

        api_fixture_id = str(
            getattr(fixture, "api_football_fixture_id", None)
            or f"match-{fixture.match_id}"
        )
        fixture_key = (
            f"beton:{event.source_event_id}"
            f"|api:{api_fixture_id}"
        )

        sides = (
            (
                event.home_source_competitor_id,
                event.home_name,
                fixture.home_api_team_id,
                fixture.home_name,
            ),
            (
                event.away_source_competitor_id,
                event.away_name,
                fixture.away_api_team_id,
                fixture.away_name,
            ),
        )

        for competitor_id, beton_name, api_team_id, api_name in sides:
            if competitor_id is None or api_team_id is None:
                continue

            comparison = compare_team_names(
                beton_name,
                api_name,
            )

            normalized_exact = (
                comparison.structural_compatible
                and bool(
                    comparison.source.punctuation_normalized
                )
                and (
                    comparison.source.punctuation_normalized
                    == comparison.candidate.punctuation_normalized
                )
            )

            generic_safe = (
                comparison.structural_compatible
                and comparison.safe_rule in direct_safe_rules
            )

            # Important:
            # do NOT infer a team mapping merely because the whole fixture
            # was accepted. This side needs its own direct identity evidence.
            if not (normalized_exact or generic_safe):
                continue

            observations.append(
                TeamMappingObservation(
                    beton_competitor_id=str(competitor_id),
                    api_team_id=str(api_team_id),
                    evidence_type=TeamEvidenceType.SAFE_MAPPING,
                    fixture_key=fixture_key,
                    local_date=snapshot.local_date,
                    snapshot_sha256=snapshot.sha256,
                    captured_at=snapshot.captured_at,
                    beton_name=beton_name,
                    api_name=api_name,
                    beton_event_id=str(event.source_event_id),
                    api_fixture_id=api_fixture_id,
                )
            )

    return observations

def proposed_alias_observations(
    snapshot: HistoricalSnapshot,
    aliases: Iterable[dict],
) -> list[TeamMappingObservation]:
    """Record proposed aliases as shadow evidence only.

    These observations are deliberately NOT treated as safe support when
    classifying repeated mappings. An alias must not confirm itself.
    """

    observations: list[TeamMappingObservation] = []

    for alias in aliases:
        competitor_id = alias.get("beton_competitor_id")
        api_team_id = alias.get("api_football_team_id")

        if competitor_id is None or api_team_id is None:
            continue

        event_ids = {
            str(value)
            for value in alias.get("event_ids", ())
            if value is not None
        }

        if not event_ids:
            for evidence in alias.get("event_evidence", ()) or ():
                event_id = evidence.get("event_id")
                if event_id is not None:
                    event_ids.add(str(event_id))

        # Keep one shadow observation even if an older audit row does not
        # expose event IDs. It remains PROPOSED_ONLY and cannot promote itself.
        if not event_ids:
            event_ids = {
                f"unknown-{competitor_id}-{api_team_id}"
            }

        for event_id in sorted(event_ids):
            observations.append(
                TeamMappingObservation(
                    beton_competitor_id=str(competitor_id),
                    api_team_id=str(api_team_id),
                    evidence_type=TeamEvidenceType.PROPOSED_ALIAS,
                    fixture_key=f"beton:{event_id}",
                    local_date=snapshot.local_date,
                    snapshot_sha256=snapshot.sha256,
                    captured_at=snapshot.captured_at,
                    beton_name=alias.get("beton_name"),
                    api_name=alias.get("api_football_name"),
                    beton_event_id=event_id,
                    api_fixture_id=None,
                )
            )

    return observations


def _deduplicate(
    observations: Iterable[TeamMappingObservation],
) -> list[TeamMappingObservation]:
    unique = {}

    for observation in observations:
        key = (
            observation.beton_competitor_id,
            observation.api_team_id,
            observation.evidence_type,
            observation.fixture_key,
            observation.local_date,
            observation.snapshot_sha256,
        )
        unique.setdefault(key, observation)

    return list(unique.values())


def _classification(
    *,
    safe_independent_support: int,
    safe_snapshot_count: int,
    safe_distinct_dates: int,
    proposed_support: int,
    conflict_count: int,
) -> str:
    if conflict_count:
        return "CONFLICTING"

    if safe_independent_support >= 3 and safe_distinct_dates >= 2:
        return "STRONG_REPEATED_CANDIDATE"

    if safe_independent_support >= 2:
        return "REPEATED_CONSISTENT"

    if safe_independent_support == 1 and safe_snapshot_count >= 2:
        return "REPEATED_SAME_FIXTURE"

    if safe_independent_support == 1:
        return "SINGLE_OBSERVATION"

    if proposed_support:
        return "PROPOSED_ONLY"

    return "NO_EVIDENCE"


def aggregate_team_mapping_evidence(
    observations: Iterable[TeamMappingObservation],
) -> list[dict]:
    observations = _deduplicate(observations)

    by_competitor: dict[
        str,
        dict[str, list[TeamMappingObservation]],
    ] = defaultdict(lambda: defaultdict(list))

    for observation in observations:
        by_competitor[
            observation.beton_competitor_id
        ][observation.api_team_id].append(observation)

    rows = []

    for competitor_id, targets in by_competitor.items():
        all_target_ids = set(targets)

        for api_team_id, items in targets.items():
            safe = [
                row
                for row in items
                if row.evidence_type == TeamEvidenceType.SAFE_MAPPING
            ]
            proposed = [
                row
                for row in items
                if row.evidence_type == TeamEvidenceType.PROPOSED_ALIAS
            ]

            # The independent support unit is a distinct fixture on a
            # particular local day. Re-capturing the same fixture does not
            # increase support.
            safe_units = {
                (row.local_date, row.fixture_key)
                for row in safe
            }
            proposed_units = {
                (row.local_date, row.fixture_key)
                for row in proposed
            }

            safe_dates = {row.local_date for row in safe}
            proposed_dates = {row.local_date for row in proposed}

            safe_snapshots = {
                row.snapshot_sha256 for row in safe
            }
            all_snapshots = {
                row.snapshot_sha256 for row in items
            }

            other_targets = sorted(
                all_target_ids - {api_team_id}
            )

            first_seen = min(
                row.captured_at for row in items
            )
            last_seen = max(
                row.captured_at for row in items
            )

            classification = _classification(
                safe_independent_support=len(safe_units),
                safe_snapshot_count=len(safe_snapshots),
                safe_distinct_dates=len(safe_dates),
                proposed_support=len(proposed_units),
                conflict_count=len(other_targets),
            )

            rows.append(
                {
                    "beton_competitor_id": competitor_id,
                    "api_team_id": api_team_id,
                    "classification": classification,
                    "snapshot_count": len(all_snapshots),
                    "safe_snapshot_count": len(safe_snapshots),
                    "distinct_fixture_count": len(
                        {row.fixture_key for row in safe}
                    ),
                    "distinct_date_count": len(safe_dates),
                    "independent_support_count": len(safe_units),
                    "safe_support_count": len(safe_units),
                    "proposed_alias_support_count": len(
                        proposed_units
                    ),
                    "proposed_alias_distinct_date_count": len(
                        proposed_dates
                    ),
                    "conflict_count": len(other_targets),
                    "conflicting_api_team_ids": other_targets,
                    "first_seen": first_seen.isoformat(),
                    "last_seen": last_seen.isoformat(),
                    "beton_names": sorted(
                        {
                            row.beton_name
                            for row in items
                            if row.beton_name
                        }
                    ),
                    "api_names": sorted(
                        {
                            row.api_name
                            for row in items
                            if row.api_name
                        }
                    ),
                }
            )

    priority = {
        "CONFLICTING": 0,
        "STRONG_REPEATED_CANDIDATE": 1,
        "REPEATED_CONSISTENT": 2,
        "REPEATED_SAME_FIXTURE": 3,
        "SINGLE_OBSERVATION": 4,
        "PROPOSED_ONLY": 5,
        "NO_EVIDENCE": 6,
    }

    return sorted(
        rows,
        key=lambda row: (
            priority.get(row["classification"], 99),
            -row["safe_support_count"],
            row["beton_competitor_id"],
            row["api_team_id"],
        ),
    )


def evidence_summary(rows: Iterable[dict]) -> dict:
    rows = list(rows)
    counts = Counter(
        row["classification"] for row in rows
    )

    return {
        "mapping_pairs": len(rows),
        "competitor_ids": len(
            {row["beton_competitor_id"] for row in rows}
        ),
        "classification_counts": dict(sorted(counts.items())),
        "safe_supported_pairs": sum(
            row["safe_support_count"] > 0 for row in rows
        ),
        "proposed_only_pairs": sum(
            row["classification"] == "PROPOSED_ONLY"
            for row in rows
        ),
        "conflicting_pairs": sum(
            row["classification"] == "CONFLICTING"
            for row in rows
        ),
    }
