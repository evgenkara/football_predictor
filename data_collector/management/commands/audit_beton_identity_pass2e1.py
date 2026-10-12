"""BETON Identity v1.2 Pass 2E.

Longitudinal-history-assisted canonical fixture diagnostic.

Purpose:
    Use immutable BETON snapshot history to improve the BETON -> API-Football
    identity search.

Evidence layers:
    1. Historical BETON competitor-name variants.
    2. Historical BETON kickoff observations.
    3. Empirical BETON-minus-API kickoff offsets learned from trusted matches.
    4. Current team-pair identity.
    5. Competition/country as contextual evidence.
    6. Collision diagnostics.

This command is SHADOW ONLY.
No identity mapping is promoted or persisted.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from statistics import median

from django.core.management.base import BaseCommand, CommandError

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.competition_resolution import (
    competition_structure_compatible,
    country_compatibility,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.beton_altenar.team_resolution import compare_team_names
from data_collector.management.commands.audit_beton_primary_v1 import _events


TARGET_DATE = "2026-10-01"
HISTORY_ROOT = Path("cache/beton_altenar/history")
OUTPUT_DIR = Path("artifacts/odds_beton_identity_v1_2/pass2e")
V11_RECOVERED = Path(
    "artifacts/odds_beton_identity_v1_1/recovered_safe.json"
)

# Frozen V1.2 shadow mappings from the completed merged coverage audit.
# These are NOT promoted mappings. They are excluded from the remaining
# identity search so Pass 2E.1 analyses only the true unresolved cohort.
V12_SHADOW_MAPPINGS = {
    "17708312": "1637822",
    "17759062": "1638129",
    "17759190": "1641715",
    "17759194": "1641714",
    "17787608": "1594854",
    "17788591": "1638293",
    "17805441": "1640073",
    "17823217": "1555166",
    "17823225": "1594852",
    "17823228": "1555165",
    "17823231": "1555167",
    "17823232": "1555169",
    "17828743": "1621895",
    "17833315": "1612058",
    "17839913": "1636199",
    "17841645": "1621623",
    "17843065": "1612072",
    "17849463": "1631695",
    "17851797": "1628900",
    "17883316": "1642984",
    "17888965": "1630319",
}


@dataclass(frozen=True)
class OffsetStats:
    median_seconds: float
    count: int


def _dump(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def _event_id(event) -> str:
    return str(event.source_event_id)


def _fixture_id(fixture) -> str:
    return str(fixture.api_football_fixture_id)


def _name_score(left: str | None, right: str | None) -> tuple[float, dict]:
    result = compare_team_names(left or "", right or "")

    if not result.structural_compatible:
        return 0.0, {
            "structural_compatible": False,
            "safe_rule": None,
        }

    if result.raw_exact:
        score = 100.0
    elif result.casefold_exact:
        score = 99.5
    elif result.unicode_exact:
        score = 99.0
    elif result.diacritic_insensitive_exact:
        score = 98.0
    elif result.designator_normalized_exact:
        score = 97.0
    elif result.token_set_equal:
        score = 96.5
    elif result.abbreviation_relationship:
        score = 95.0
    else:
        score = (
            result.ordered_token_similarity * 0.50
            + result.edit_similarity * 0.30
            + result.token_overlap * 20.0
        )
        score = min(score, 94.0)

    return round(score, 3), {
        "structural_compatible": True,
        "safe_rule": result.safe_rule,
        "raw_exact": result.raw_exact,
        "casefold_exact": result.casefold_exact,
        "unicode_exact": result.unicode_exact,
        "diacritic_insensitive_exact": result.diacritic_insensitive_exact,
        "designator_normalized_exact": result.designator_normalized_exact,
        "token_set_equal": result.token_set_equal,
        "token_overlap": result.token_overlap,
        "ordered_token_similarity": result.ordered_token_similarity,
        "edit_similarity": result.edit_similarity,
        "abbreviation_relationship": result.abbreviation_relationship,
    }


def _best_name_against_variants(
    current_name: str | None,
    fixture_name: str | None,
    historical_names: set[str],
) -> tuple[float, dict]:
    candidates = {current_name or ""}
    candidates.update(name for name in historical_names if name)

    best_score = -1.0
    best_detail = {}
    best_name = current_name

    for name in sorted(candidates):
        score, detail = _name_score(name, fixture_name)
        if score > best_score:
            best_score = score
            best_detail = detail
            best_name = name

    best_detail = dict(best_detail)
    best_detail["matched_variant"] = best_name
    best_detail["current_name"] = current_name

    return best_score, best_detail


def _time_bonus(seconds: float) -> float:
    delta = abs(seconds)

    if delta <= 5 * 60:
        return 8.0
    if delta <= 30 * 60:
        return 6.0
    if delta <= 60 * 60:
        return 4.0
    if delta <= 2 * 3600:
        return 3.0
    if delta <= 6 * 3600:
        return 1.0
    return 0.0


def _median_offset(rows: list[float]) -> OffsetStats | None:
    if not rows:
        return None
    return OffsetStats(
        median_seconds=float(median(rows)),
        count=len(rows),
    )


def _choose_offset(
    event,
    champ_offsets: dict[str, OffsetStats],
    category_offsets: dict[str, OffsetStats],
    global_offset: OffsetStats | None,
) -> tuple[OffsetStats | None, str]:
    champ_id = str(event.source_champ_id) if event.source_champ_id else None
    category_id = (
        str(event.source_category_id)
        if event.source_category_id
        else None
    )

    if champ_id and champ_id in champ_offsets:
        stats = champ_offsets[champ_id]
        if stats.count >= 2:
            return stats, "CHAMP"

    if category_id and category_id in category_offsets:
        stats = category_offsets[category_id]
        if stats.count >= 3:
            return stats, "CATEGORY"

    if global_offset and global_offset.count >= 8:
        return global_offset, "GLOBAL"

    return None, "NONE"


def _build_longitudinal_index(snapshots):
    parser = BetonAltenarParser()

    by_event = defaultdict(list)
    competitor_names = defaultdict(set)
    competitor_kickoffs = defaultdict(list)

    for snapshot in snapshots:
        try:
            parsed = parser.normalize_response(snapshot.payload)
        except Exception:
            continue

        for event in parsed.events:
            event_id = _event_id(event)

            if event.kickoff is not None:
                by_event[event_id].append(
                    {
                        "captured_at": snapshot.captured_at.isoformat(),
                        "scope": getattr(snapshot, "scope", None),
                        "source_event_id": event_id,
                        "kickoff": event.kickoff.isoformat(),
                        "home_name": event.home_name,
                        "away_name": event.away_name,
                        "home_competitor_id": str(
                            event.home_source_competitor_id
                        )
                        if event.home_source_competitor_id is not None
                        else None,
                        "away_competitor_id": str(
                            event.away_source_competitor_id
                        )
                        if event.away_source_competitor_id is not None
                        else None,
                        "source_champ_id": (
                            str(event.source_champ_id)
                            if event.source_champ_id is not None
                            else None
                        ),
                        "source_category_id": (
                            str(event.source_category_id)
                            if event.source_category_id is not None
                            else None
                        ),
                    }
                )

                if event.home_source_competitor_id is not None:
                    competitor_names[
                        str(event.home_source_competitor_id)
                    ].add(event.home_name)

                if event.away_source_competitor_id is not None:
                    competitor_names[
                        str(event.away_source_competitor_id)
                    ].add(event.away_name)

                if event.home_source_competitor_id is not None:
                    competitor_kickoffs[
                        str(event.home_source_competitor_id)
                    ].append(event.kickoff)

                if event.away_source_competitor_id is not None:
                    competitor_kickoffs[
                        str(event.away_source_competitor_id)
                    ].append(event.kickoff)

    return by_event, competitor_names, competitor_kickoffs


def _load_v11_ids() -> dict[str, str]:
    if not V11_RECOVERED.exists():
        raise CommandError(
            f"missing required artifact: {V11_RECOVERED}"
        )

    payload = json.loads(
        V11_RECOVERED.read_text(encoding="utf-8")
    )

    result = {}

    def walk(value):
        if isinstance(value, dict):
            if (
                value.get("beton_event_id") is not None
                and value.get("api_fixture_id") is not None
            ):
                result[str(value["beton_event_id"])] = str(
                    value["api_fixture_id"]
                )

            for child in value.values():
                walk(child)

        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return result


def _trusted_mappings(events, fixtures):
    run = resolve_safe_fixtures(events, fixtures)

    mappings = {}

    for row in run.resolutions:
        if row.classification != MatchClassification.MATCHED_HIGH_CONFIDENCE:
            continue

        event = row.match_result.event
        fixture = row.match_result.fixture

        if fixture is None:
            continue

        mappings[_event_id(event)] = _fixture_id(fixture)

    v11 = _load_v11_ids()

    for event_id, fixture_id in v11.items():
        mappings.setdefault(event_id, fixture_id)

    return mappings


def _build_offset_models(events_by_id, fixture_by_id, trusted):
    champ_values = defaultdict(list)
    category_values = defaultdict(list)
    global_values = []

    for event_id, fixture_id in trusted.items():
        event_rows = events_by_id.get(event_id)
        fixture = fixture_by_id.get(fixture_id)

        if not event_rows or fixture is None or fixture.kickoff is None:
            continue

        # Prefer the observation nearest to the target event's canonical
        # kickoff. This avoids old rescheduled values dominating the offset.
        target = min(
            event_rows,
            key=lambda row: abs(
                (
                    __import__("datetime").datetime.fromisoformat(
                        row["kickoff"]
                    )
                    - fixture.kickoff
                ).total_seconds()
            ),
        )

        from datetime import datetime

        beton_kickoff = datetime.fromisoformat(target["kickoff"])
        delta = (beton_kickoff - fixture.kickoff).total_seconds()

        global_values.append(delta)

        if target["source_champ_id"]:
            champ_values[target["source_champ_id"]].append(delta)

        if target["source_category_id"]:
            category_values[target["source_category_id"]].append(delta)

    return (
        {
            key: _median_offset(values)
            for key, values in champ_values.items()
            if values
        },
        {
            key: _median_offset(values)
            for key, values in category_values.items()
            if values
        },
        _median_offset(global_values),
    )


def _candidate(
    event,
    fixture,
    competitor_names,
    event_history,
    offset_stats,
    offset_source,
):
    home_id = (
        str(event.home_source_competitor_id)
        if event.home_source_competitor_id is not None
        else None
    )
    away_id = (
        str(event.away_source_competitor_id)
        if event.away_source_competitor_id is not None
        else None
    )

    home_variants = competitor_names.get(home_id, set())
    away_variants = competitor_names.get(away_id, set())

    direct_home, direct_home_detail = _best_name_against_variants(
        event.home_name,
        fixture.home_name,
        home_variants,
    )
    direct_away, direct_away_detail = _best_name_against_variants(
        event.away_name,
        fixture.away_name,
        away_variants,
    )

    swapped_home, swapped_home_detail = _best_name_against_variants(
        event.home_name,
        fixture.away_name,
        home_variants,
    )
    swapped_away, swapped_away_detail = _best_name_against_variants(
        event.away_name,
        fixture.home_name,
        away_variants,
    )

    direct_pair_min = min(direct_home, direct_away)
    direct_pair_avg = (direct_home + direct_away) / 2.0

    swapped_pair_min = min(swapped_home, swapped_away)
    swapped_pair_avg = (swapped_home + swapped_away) / 2.0

    if swapped_pair_min > direct_pair_min or (
        swapped_pair_min == direct_pair_min
        and swapped_pair_avg > direct_pair_avg
    ):
        orientation = "SWAPPED"
        home_score = swapped_home
        away_score = swapped_away
        home_detail = swapped_home_detail
        away_detail = swapped_away_detail
    else:
        orientation = "DIRECT"
        home_score = direct_home
        away_score = direct_away
        home_detail = direct_home_detail
        away_detail = direct_away_detail

    if not fixture.kickoff or not event.kickoff:
        raw_delta = None
        adjusted_delta = None
    else:
        raw_delta = (
            event.kickoff - fixture.kickoff
        ).total_seconds()

        offset = (
            offset_stats.median_seconds
            if offset_stats is not None
            else 0.0
        )

        adjusted_delta = abs(raw_delta - offset)

    history_best_delta = None

    if fixture.kickoff and event_history:
        from datetime import datetime

        values = []

        for row in event_history:
            try:
                observed = datetime.fromisoformat(row["kickoff"])
            except Exception:
                continue

            values.append(
                abs(
                    (observed - fixture.kickoff).total_seconds()
                )
            )

        if values:
            history_best_delta = min(values)

    competition = competition_structure_compatible(
        event,
        fixture,
    )
    country = country_compatibility(
        event,
        fixture,
    )

    if not direct_home_detail.get("structural_compatible", True):
        return None
    if not direct_away_detail.get("structural_compatible", True):
        return None

    # Explicit country conflict remains fail-closed for Pass 2E.
    if country is False:
        return None

    team_pair = (
        home_score * 0.75
        + away_score * 0.25
        if orientation == "DIRECT"
        else home_score * 0.75 + away_score * 0.25
    )

    # Pair minimum is the principal safety control.
    pair_min = min(home_score, away_score)
    pair_avg = (home_score + away_score) / 2.0

    score = (
        pair_min * 0.75
        + pair_avg * 0.25
    )

    if adjusted_delta is not None:
        score += _time_bonus(adjusted_delta)

    if competition is True:
        score += 2.0

    if country is True:
        score += 1.0

    current_home, _ = _name_score(
        event.home_name,
        fixture.home_name
        if orientation == "DIRECT"
        else fixture.away_name,
    )
    current_away, _ = _name_score(
        event.away_name,
        fixture.away_name
        if orientation == "DIRECT"
        else fixture.home_name,
    )

    current_pair_min = min(current_home, current_away)

    history_name_gain = pair_min - current_pair_min

    if history_name_gain >= 15:
        score += 4.0
    elif history_name_gain >= 8:
        score += 2.0

    if len(event_history) >= 2:
        score += 1.0

    return {
        "api_fixture_id": _fixture_id(fixture),
        "api_match_id": fixture.match_id,
        "api_teams": [fixture.home_name, fixture.away_name],
        "beton_teams": [event.home_name, event.away_name],
        "orientation": orientation,
        "home_score": round(home_score, 3),
        "away_score": round(away_score, 3),
        "pair_min": round(pair_min, 3),
        "pair_avg": round(pair_avg, 3),
        "pair_score": round(score, 3),
        "current_pair_min": round(current_pair_min, 3),
        "history_name_gain": round(history_name_gain, 3),
        "history_snapshots": len(event_history),
        "raw_delta_seconds": raw_delta,
        "raw_delta_hours": (
            round(raw_delta / 3600.0, 3)
            if raw_delta is not None
            else None
        ),
        "adjusted_delta_seconds": adjusted_delta,
        "adjusted_delta_hours": (
            round(adjusted_delta / 3600.0, 3)
            if adjusted_delta is not None
            else None
        ),
        "history_best_delta_seconds": history_best_delta,
        "offset_source": offset_source,
        "offset_median_seconds": (
            offset_stats.median_seconds
            if offset_stats is not None
            else None
        ),
        "offset_support": (
            offset_stats.count
            if offset_stats is not None
            else 0
        ),
        "competition": competition,
        "country": country,
        "home_detail": home_detail,
        "away_detail": away_detail,
    }


def _classification(row, collision_count: int) -> str:
    if row is None:
        return "NO_TEAM_PAIR"

    pair_min = row["pair_min"]
    pair_score = row["pair_score"]

    if collision_count > 1:
        if pair_min >= 90 and pair_score >= 92:
            return "COLLISION_STRONG"
        if pair_min >= 75 and pair_score >= 78:
            return "COLLISION_REVIEW"
        return "COLLISION_WEAK"

    if pair_min >= 90 and pair_score >= 92:
        return "LONGITUDINAL_STRONG"

    if pair_min >= 75 and pair_score >= 78:
        return "LONGITUDINAL_REVIEW"

    return "LONGITUDINAL_WEAK"


class Command(BaseCommand):
    help = "BETON identity v1.2 Pass 2E longitudinal shadow diagnostic"

    def add_arguments(self, parser):
        parser.add_argument(
            "--history-root",
            default=str(HISTORY_ROOT),
        )
        parser.add_argument(
            "--output-dir",
            default=str(OUTPUT_DIR),
        )
        parser.add_argument(
            "--target-date",
            default=TARGET_DATE,
        )
        parser.add_argument(
            "--top",
            type=int,
            default=20,
        )

    def handle(self, *args, **options):
        history_root = options["history_root"]
        output = Path(options["output_dir"])
        target_date = options["target_date"]

        snapshots = discover_snapshots(history_root)

        target_snapshots = [
            row
            for row in snapshots
            if row.local_date.isoformat() == target_date
        ]

        if not target_snapshots:
            raise CommandError(
                f"no snapshots for target date {target_date}"
            )

        target_snapshots.sort(key=lambda row: row.captured_at)
        late = target_snapshots[-1]

        context = load_snapshot_api_context(late)

        if context.status != ApiContextStatus.AVAILABLE_VALID:
            raise CommandError(
                f"API context unavailable: {context.status}"
            )

        events = _events(late)
        fixtures = fixtures_from_api_context(context)

        if len(events) != 158:
            raise CommandError(
                f"expected 158 BETON events, got {len(events)}"
            )

        if len(fixtures) != 127:
            raise CommandError(
                f"expected 127 API fixtures, got {len(fixtures)}"
            )

        fixture_by_id = {
            _fixture_id(fixture): fixture
            for fixture in fixtures
        }

        # -----------------------------------------------------------------
        # Historical BETON index
        # -----------------------------------------------------------------
        historical_snapshots = [
            row
            for row in snapshots
            if row.local_date <= late.local_date
        ]

        events_by_history_id, competitor_names, _ = (
            _build_longitudinal_index(historical_snapshots)
        )

        # -----------------------------------------------------------------
        # Trusted identity set: exact V1 SAFE + V1.1 recovered
        # -----------------------------------------------------------------
        trusted = _trusted_mappings(events, fixtures)

        if len(trusted) != 65:
            raise CommandError(
                f"expected 65 trusted mappings, got {len(trusted)}"
            )

        # -----------------------------------------------------------------
        # Learn empirical BETON -> API kickoff offsets
        # -----------------------------------------------------------------
        champ_offsets, category_offsets, global_offset = (
            _build_offset_models(
                events_by_history_id,
                fixture_by_id,
                trusted,
            )
        )

        trusted_ids = set(trusted)

        # -----------------------------------------------------------------
        # Frozen V1.2 shadow cohort
        #
        # These mappings are known from the completed V1.2 merged
        # coverage audit, but remain SHADOW ONLY. They must not:
        #
        #   1. become trusted evidence;
        #   2. participate in offset-model training;
        #   3. remain inside the unresolved cohort;
        #   4. remain available as candidate API fixtures for another
        #      unresolved BETON event.
        # -----------------------------------------------------------------
        v12_shadow_ids = set(V12_SHADOW_MAPPINGS)

        if trusted_ids & v12_shadow_ids:
            raise CommandError(
                "V1.2 shadow cohort overlaps trusted V1/V1.1 events"
            )

        v12_shadow_fixture_ids = set(V12_SHADOW_MAPPINGS.values())

        trusted_fixture_ids = set(trusted.values())

        if len(trusted_fixture_ids) != 65:
            raise CommandError(
                "expected 65 distinct trusted API fixtures, got "
                f"{len(trusted_fixture_ids)}"
            )

        if v12_shadow_fixture_ids & trusted_fixture_ids:
            raise CommandError(
                "V1.2 shadow targets overlap trusted API fixtures"
            )

        event_ids = {
            _event_id(event)
            for event in events
        }

        missing_shadow_events = (
            v12_shadow_ids - event_ids
        )
        if missing_shadow_events:
            raise CommandError(
                "V1.2 shadow events missing from frozen BETON input: "
                + ", ".join(sorted(missing_shadow_events))
            )

        fixture_ids = {
            _fixture_id(fixture)
            for fixture in fixtures
        }

        missing_shadow_fixtures = (
            v12_shadow_fixture_ids - fixture_ids
        )
        if missing_shadow_fixtures:
            raise CommandError(
                "V1.2 shadow API targets missing from frozen API input: "
                + ", ".join(sorted(missing_shadow_fixtures))
            )

        # -----------------------------------------------------------------
        # TRUE UNRESOLVED COHORT
        # -----------------------------------------------------------------
        unresolved = [
            event
            for event in events
            if (
                _event_id(event) not in trusted_ids
                and _event_id(event) not in v12_shadow_ids
            )
        ]

        if len(unresolved) != 72:
            raise CommandError(
                f"expected 72 true unresolved events, got {len(unresolved)}"
            )

        # API fixtures still available for the unresolved search.
        #
        # 127 total
        # - 65 trusted targets
        # - 21 V1.2 shadow targets
        # = 41 available canonical fixtures
        candidate_fixtures = [
            fixture
            for fixture in fixtures
            if (
                _fixture_id(fixture) not in trusted_fixture_ids
                and _fixture_id(fixture) not in v12_shadow_fixture_ids
            )
        ]

        if len(candidate_fixtures) != 41:
            raise CommandError(
                "expected 41 available API fixtures after trusted + "
                f"V1.2 shadow exclusion, got {len(candidate_fixtures)}"
            )

        # -----------------------------------------------------------------
        # Candidate generation
        # -----------------------------------------------------------------
        candidate_rows = []

        for event in unresolved:
            event_id = _event_id(event)
            history = events_by_history_id.get(event_id, [])

            offset_stats, offset_source = _choose_offset(
                event,
                champ_offsets,
                category_offsets,
                global_offset,
            )

            candidates = []

            for fixture in candidate_fixtures:
                row = _candidate(
                    event,
                    fixture,
                    competitor_names,
                    history,
                    offset_stats,
                    offset_source,
                )

                if row is not None:
                    candidates.append(row)

            candidates.sort(
                key=lambda row: (
                    row["pair_score"],
                    row["pair_min"],
                    row["pair_avg"],
                ),
                reverse=True,
            )

            candidate_rows.append(
                {
                    "beton_event_id": event_id,
                    "beton_teams": [
                        event.home_name,
                        event.away_name,
                    ],
                    "beton_kickoff": (
                        event.kickoff.isoformat()
                        if event.kickoff
                        else None
                    ),
                    "beton_competitor_ids": [
                        (
                            str(event.home_source_competitor_id)
                            if event.home_source_competitor_id is not None
                            else None
                        ),
                        (
                            str(event.away_source_competitor_id)
                            if event.away_source_competitor_id is not None
                            else None
                        ),
                    ],
                    "history_observations": len(history),
                    "history_name_variants": {
                        "home": sorted(
                            competitor_names.get(
                                str(event.home_source_competitor_id),
                                set(),
                            )
                        ),
                        "away": sorted(
                            competitor_names.get(
                                str(event.away_source_competitor_id),
                                set(),
                            )
                        ),
                    },
                    "offset_source": offset_source,
                    "offset_support": (
                        offset_stats.count
                        if offset_stats
                        else 0
                    ),
                    "offset_hours": (
                        round(
                            offset_stats.median_seconds / 3600.0,
                            3,
                        )
                        if offset_stats
                        else None
                    ),
                    "candidates": candidates,
                }
            )

        # -----------------------------------------------------------------
        # Best candidate + collision analysis
        # -----------------------------------------------------------------
        claims = defaultdict(list)

        for row in candidate_rows:
            if row["candidates"]:
                best = row["candidates"][0]
                claims[best["api_fixture_id"]].append(
                    (
                        row["beton_event_id"],
                        best["pair_score"],
                    )
                )

        collision_map = {
            fixture_id: sorted(
                values,
                key=lambda item: item[1],
                reverse=True,
            )
            for fixture_id, values in claims.items()
            if len(values) > 1
        }

        rows = []

        for row in candidate_rows:
            best = row["candidates"][0] if row["candidates"] else None

            if best is None:
                classification = "NO_TEAM_PAIR"
                collision_count = 0
            else:
                collision_count = len(
                    claims.get(best["api_fixture_id"], [])
                )
                classification = _classification(
                    best,
                    collision_count,
                )

            second_score = (
                row["candidates"][1]["pair_score"]
                if len(row["candidates"]) >= 2
                else None
            )

            margin = (
                best["pair_score"] - second_score
                if best is not None and second_score is not None
                else None
            )

            rows.append(
                {
                    "beton_event_id": row["beton_event_id"],
                    "beton_teams": row["beton_teams"],
                    "beton_kickoff": row["beton_kickoff"],
                    "history_observations": row[
                        "history_observations"
                    ],
                    "history_name_variants": row[
                        "history_name_variants"
                    ],
                    "offset_source": row["offset_source"],
                    "offset_support": row["offset_support"],
                    "offset_hours": row["offset_hours"],
                    "classification": classification,
                    "collision_count": collision_count,
                    "best_candidate_margin": (
                        round(margin, 3)
                        if margin is not None
                        else None
                    ),
                    "best": best,
                    "top_candidates": row["candidates"][
                        : options["top"]
                    ],
                }
            )

        # -----------------------------------------------------------------
        # Summary
        # -----------------------------------------------------------------
        counts = Counter(
            row["classification"]
            for row in rows
        )

        historical_rescue_names = sum(
            1
            for row in rows
            if row["best"]
            and row["best"]["history_name_gain"] >= 8
        )

        adjusted_time_rescues = sum(
            1
            for row in rows
            if (
                row["best"]
                and row["best"]["raw_delta_seconds"] is not None
                and row["best"]["adjusted_delta_seconds"] is not None
                and abs(row["best"]["raw_delta_seconds"])
                > 30 * 60
                and row["best"]["adjusted_delta_seconds"]
                <= 30 * 60
            )
        )

        unique_best = sum(
            1
            for row in rows
            if row["best"]
            and row["collision_count"] == 1
        )

        api_claimed_by_trusted = set(trusted.values())

        api_without_trusted = [
            {
                "api_fixture_id": _fixture_id(fixture),
                "api_teams": [
                    fixture.home_name,
                    fixture.away_name,
                ],
                "kickoff": (
                    fixture.kickoff.isoformat()
                    if fixture.kickoff
                    else None
                ),
            }
            for fixture in fixtures
            if _fixture_id(fixture)
            not in api_claimed_by_trusted
        ]

        report = {
            "schema_version": "odds_beton_identity_v1_2_pass2e",
            "target_date": target_date,
            "summary": {
                "beton_events": len(events),
                "api_fixtures": len(fixtures),
                "trusted_v1_v1_1": len(trusted),
                "unresolved": len(unresolved),
                "history_snapshots_scanned": len(
                    historical_snapshots
                ),
                "event_history_ids": len(
                    events_by_history_id
                ),
                "competitor_history_ids": len(
                    competitor_names
                ),
                "champ_offset_models": len(
                    champ_offsets
                ),
                "category_offset_models": len(
                    category_offsets
                ),
                "global_offset": (
                    {
                        "median_seconds": global_offset.median_seconds,
                        "count": global_offset.count,
                    }
                    if global_offset
                    else None
                ),
                "unique_best_candidates": unique_best,
                "historical_name_rescues": historical_rescue_names,
                "adjusted_time_rescues": adjusted_time_rescues,
                "classification_counts": dict(
                    sorted(counts.items())
                ),
                "collision_fixtures": len(
                    collision_map
                ),
                "api_without_trusted_beton": len(
                    api_without_trusted
                ),
            },
            "offset_models": {
                "champ": {
                    key: {
                        "median_seconds": value.median_seconds,
                        "median_hours": round(
                            value.median_seconds / 3600.0,
                            3,
                        ),
                        "support": value.count,
                    }
                    for key, value in sorted(
                        champ_offsets.items()
                    )
                },
                "category": {
                    key: {
                        "median_seconds": value.median_seconds,
                        "median_hours": round(
                            value.median_seconds / 3600.0,
                            3,
                        ),
                        "support": value.count,
                    }
                    for key, value in sorted(
                        category_offsets.items()
                    )
                },
            },
            "collision_map": {
                fixture_id: [
                    {
                        "beton_event_id": event_id,
                        "pair_score": score,
                    }
                    for event_id, score in values
                ]
                for fixture_id, values in sorted(
                    collision_map.items()
                )
            },
            "api_without_trusted_beton": api_without_trusted,
            "events": rows,
        }

        _dump(
            output / "pass2e_diagnostic.json",
            report,
        )

        # -----------------------------------------------------------------
        # Console
        # -----------------------------------------------------------------
        self.stdout.write("")
        self.stdout.write("=" * 108)
        self.stdout.write(
            "BETON IDENTITY v1.2 — PASS 2E LONGITUDINAL SHADOW"
        )
        self.stdout.write("=" * 108)

        self.stdout.write(
            f"BETON events:             {len(events)}"
        )
        self.stdout.write(
            f"API fixtures:             {len(fixtures)}"
        )
        self.stdout.write(
            f"Trusted V1/V1.1:          {len(trusted)}"
        )
        self.stdout.write(
            f"Unresolved:               {len(unresolved)}"
        )

        self.stdout.write("")
        self.stdout.write("-" * 108)
        self.stdout.write("LONGITUDINAL EVIDENCE")
        self.stdout.write("-" * 108)

        self.stdout.write(
            f"Snapshots scanned:        {len(historical_snapshots)}"
        )
        self.stdout.write(
            f"BETON event histories:    {len(events_by_history_id)}"
        )
        self.stdout.write(
            f"Competitor histories:     {len(competitor_names)}"
        )
        self.stdout.write(
            f"Historical name rescues:  {historical_rescue_names}"
        )
        self.stdout.write(
            f"Adjusted time rescues:    {adjusted_time_rescues}"
        )

        self.stdout.write("")
        self.stdout.write("-" * 108)
        self.stdout.write("CLASSIFICATION")
        self.stdout.write("-" * 108)

        for key in (
            "LONGITUDINAL_STRONG",
            "COLLISION_STRONG",
            "LONGITUDINAL_REVIEW",
            "COLLISION_REVIEW",
            "LONGITUDINAL_WEAK",
            "COLLISION_WEAK",
            "NO_TEAM_PAIR",
        ):
            self.stdout.write(
                f"{key:<30}: {counts.get(key, 0)}"
            )

        self.stdout.write("")
        self.stdout.write("-" * 108)
        self.stdout.write("TOP LONGITUDINAL CANDIDATES")
        self.stdout.write("-" * 108)

        printable = [
            row
            for row in rows
            if row["best"] is not None
        ]

        printable.sort(
            key=lambda row: row["best"]["pair_score"],
            reverse=True,
        )

        for row in printable[: options["top"]]:
            best = row["best"]

            self.stdout.write(
                f'{row["beton_event_id"]} | '
                f'{row["beton_teams"][0]} — '
                f'{row["beton_teams"][1]}'
            )

            self.stdout.write(
                f'    -> {best["api_fixture_id"]} | '
                f'{best["api_teams"][0]} — '
                f'{best["api_teams"][1]} | '
                f'{best["orientation"]} | '
                f'PAIR={best["pair_score"]:.3f} | '
                f'MIN={best["pair_min"]:.3f} | '
                f'RAW={best["raw_delta_hours"]}h | '
                f'ADJ={best["adjusted_delta_hours"]}h | '
                f'{row["classification"]}'
            )

            self.stdout.write(
                f'    HISTORY={row["history_observations"]} | '
                f'OFFSET={row["offset_source"]}/'
                f'{row["offset_support"]} | '
                f'NAME_GAIN={best["history_name_gain"]:.3f}'
            )

        self.stdout.write("")
        self.stdout.write("-" * 108)
        self.stdout.write("COLLISIONS")
        self.stdout.write("-" * 108)

        for fixture_id, values in list(
            sorted(
                collision_map.items(),
                key=lambda item: (
                    -len(item[1]),
                    item[0],
                ),
            )
        )[:20]:
            self.stdout.write(
                f"{fixture_id}: "
                + ", ".join(
                    f"{event_id}({score:.2f})"
                    for event_id, score in values
                )
            )

        self.stdout.write("")
        self.stdout.write(
            f"FULL REPORT: "
            f"{output / 'pass2e_diagnostic.json'}"
        )
        self.stdout.write(
            "NO MAPPINGS PROMOTED. LONGITUDINAL SHADOW ONLY."
        )
