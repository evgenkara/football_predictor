import json
from collections import defaultdict, Counter
from datetime import datetime
from pathlib import Path

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    fixtures_from_api_context,
    load_snapshot_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.matcher import MatchClassification
from data_collector.beton_altenar.safe_resolution import resolve_safe_fixtures
from data_collector.management.commands.audit_beton_primary_v1 import _events
from data_collector.management.commands.audit_beton_identity_pass2e1 import (
    _trusted_mappings,
)

TARGET = "2026-10-01"

ROOT = Path("cache/beton_altenar/history")
RAW_DIR = Path(
    "artifacts/odds_beton_identity_v1_2/"
    "forensic_api_football_day"
)
OUT = Path(
    "artifacts/odds_beton_identity_v1_2/"
    "universe_join/passA_2026-10-01.json"
)


def pair(a, b):
    if a is None or b is None:
        return None
    return frozenset((str(a), str(b)))


def delta(a, b):
    if not a or not b:
        return None
    return abs(
        (
            datetime.fromisoformat(a)
            - datetime.fromisoformat(b)
        ).total_seconds()
    )


def latest(xs):
    return max(
        xs,
        key=lambda x:
            x.captured_at
            if hasattr(x, "captured_at")
            else x.stat().st_mtime,
    )


def add_mapping(graph, competitor_id, api_team_id):
    if competitor_id is None or api_team_id is None:
        return False

    graph[str(competitor_id)].add(str(api_team_id))
    return True


def build_historical_graph(snapshots):
    graph = defaultdict(set)

    observations = 0
    valid_contexts = 0

    historical = [
        s for s in snapshots
        if str(s.local_date) < TARGET
    ]

    for snapshot in historical:
        try:
            context = load_snapshot_api_context(snapshot)

            if context.status != ApiContextStatus.AVAILABLE_VALID:
                continue

            events = _events(snapshot)
            fixtures = fixtures_from_api_context(context)

            run = resolve_safe_fixtures(
                events,
                fixtures,
            )

        except Exception:
            continue

        valid_contexts += 1

        for resolution in run.resolutions:

            if (
                resolution.classification
                != MatchClassification.MATCHED_HIGH_CONFIDENCE
            ):
                continue

            fixture = resolution.match_result.fixture

            if fixture is None:
                continue

            event = resolution.match_result.event

            observations += int(
                add_mapping(
                    graph,
                    event.home_source_competitor_id,
                    fixture.home_api_team_id,
                )
            )

            observations += int(
                add_mapping(
                    graph,
                    event.away_source_competitor_id,
                    fixture.away_api_team_id,
                )
            )

    return (
        graph,
        historical,
        valid_contexts,
        observations,
    )


def run_join(graph, events, raw_rows):

    unique = {
        competitor_id: next(iter(team_ids))
        for competitor_id, team_ids in graph.items()
        if len(team_ids) == 1
    }

    conflicts = {
        competitor_id: sorted(team_ids)
        for competitor_id, team_ids in graph.items()
        if len(team_ids) > 1
    }

    raw_by_pair = defaultdict(list)
    raw_by_team = defaultdict(list)

    for row in raw_rows:

        p = pair(
            row.get("home_id"),
            row.get("away_id"),
        )

        if p is not None:
            raw_by_pair[p].append(row)

        for team_id in (
            row.get("home_id"),
            row.get("away_id"),
        ):
            if team_id is not None:
                raw_by_team[str(team_id)].append(row)

    rows = []
    counts = Counter()

    for event in events:

        home_competitor = (
            str(event.home_source_competitor_id)
            if event.home_source_competitor_id is not None
            else None
        )

        away_competitor = (
            str(event.away_source_competitor_id)
            if event.away_source_competitor_id is not None
            else None
        )

        home_api_team = unique.get(home_competitor)
        away_api_team = unique.get(away_competitor)

        if home_api_team and away_api_team:

            candidates = list(
                raw_by_pair.get(
                    pair(
                        home_api_team,
                        away_api_team,
                    ),
                    [],
                )
            )

            candidates.sort(
                key=lambda row:
                    delta(
                        event.kickoff.isoformat()
                        if event.kickoff
                        else None,
                        row.get("kickoff"),
                    )
                    or 10**99
            )

            if len(candidates) == 1:
                join_class = "EXACT_TEAM_PAIR_UNIQUE"
            elif candidates:
                join_class = "EXACT_TEAM_PAIR_COLLISION"
            else:
                join_class = "KNOWN_TEAM_PAIR_NOT_IN_RAW"

        elif home_api_team or away_api_team:

            known_team = home_api_team or away_api_team

            candidates = list(
                raw_by_team.get(
                    known_team,
                    [],
                )
            )

            candidates.sort(
                key=lambda row:
                    delta(
                        event.kickoff.isoformat()
                        if event.kickoff
                        else None,
                        row.get("kickoff"),
                    )
                    or 10**99
            )

            join_class = "ONE_TEAM_KNOWN"

        else:

            candidates = []
            join_class = "NO_HISTORICAL_TEAM_ID"

        counts[join_class] += 1

        rows.append(
            {
                "beton_event_id": str(
                    event.source_event_id
                ),
                "beton_home": event.home_name,
                "beton_away": event.away_name,
                "mapped_home_api_team_id": home_api_team,
                "mapped_away_api_team_id": away_api_team,
                "join_class": join_class,
                "candidates": candidates[:20],
            }
        )

    return unique, conflicts, counts, rows


snapshots = discover_snapshots(ROOT)

target = latest(
    [
        snapshot
        for snapshot in snapshots
        if str(snapshot.local_date) == TARGET
    ]
)

target_events = _events(target)

target_context = load_snapshot_api_context(target)

if target_context.status != ApiContextStatus.AVAILABLE_VALID:
    raise RuntimeError(
        f"Target API context invalid: {target_context.status}"
    )

target_fixtures = fixtures_from_api_context(
    target_context
)

trusted = _trusted_mappings(
    target_events,
    target_fixtures,
)

unresolved = [
    event
    for event in target_events
    if str(event.source_event_id)
    not in trusted
]


raw_candidates = sorted(
    RAW_DIR.glob(f"{TARGET}_*.json"),
    key=lambda path: path.stat().st_mtime,
)

if not raw_candidates:
    raise RuntimeError(
        "No RAW API-Football forensic report found"
    )

raw_path = raw_candidates[-1]

raw_payload = json.loads(
    raw_path.read_text(encoding="utf-8")
)

if raw_payload.get("target_date") != TARGET:
    raise RuntimeError(
        "RAW report target_date mismatch"
    )

raw_rows = raw_payload["fixtures"]


# ============================================================
# A1 — HISTORICAL ONLY
# ============================================================

(
    historical_graph,
    historical_snapshots,
    valid_contexts,
    historical_observations,
) = build_historical_graph(snapshots)


historical_unique, historical_conflicts, historical_counts, historical_rows = (
    run_join(
        historical_graph,
        unresolved,
        raw_rows,
    )
)


# ============================================================
# A2 — HISTORICAL + CURRENT TRUSTED
# ============================================================

expanded_graph = defaultdict(set)

for competitor_id, team_ids in historical_graph.items():
    expanded_graph[competitor_id].update(team_ids)


event_by_id = {
    str(event.source_event_id): event
    for event in target_events
}

fixture_by_id = {
    str(fixture.api_football_fixture_id): fixture
    for fixture in target_fixtures
}


for event_id, fixture_id in trusted.items():

    event = event_by_id.get(str(event_id))
    fixture = fixture_by_id.get(str(fixture_id))

    if event is None or fixture is None:
        continue

    add_mapping(
        expanded_graph,
        event.home_source_competitor_id,
        fixture.home_api_team_id,
    )

    add_mapping(
        expanded_graph,
        event.away_source_competitor_id,
        fixture.away_api_team_id,
    )


expanded_unique, expanded_conflicts, expanded_counts, expanded_rows = (
    run_join(
        expanded_graph,
        unresolved,
        raw_rows,
    )
)


report = {
    "schema_version":
        "beton_identity_v1_2_universe_join_passA_v2",

    "target_date": TARGET,
    "mode": "SHADOW_ONLY",

    "beton_events": len(target_events),
    "raw_api_fixtures": len(raw_rows),
    "trusted_current": len(trusted),
    "unresolved": len(unresolved),

    "historical_snapshots":
        len(historical_snapshots),

    "historical_valid_contexts":
        valid_contexts,

    "historical_competitor_observations":
        historical_observations,

    "historical_competitor_ids":
        len(historical_graph),

    "historical_unique_competitor_to_api_team":
        len(historical_unique),

    "historical_conflicts":
        len(historical_conflicts),

    "historical_join_counts":
        dict(sorted(historical_counts.items())),

    "expanded_competitor_ids":
        len(expanded_graph),

    "expanded_unique_competitor_to_api_team":
        len(expanded_unique),

    "expanded_conflicts":
        len(expanded_conflicts),

    "expanded_join_counts":
        dict(sorted(expanded_counts.items())),

    "raw_report":
        str(raw_path),

    "historical_rows":
        historical_rows,

    "expanded_rows":
        expanded_rows,

    "conflicts":
        expanded_conflicts,
}


OUT.parent.mkdir(
    parents=True,
    exist_ok=True,
)

OUT.write_text(
    json.dumps(
        report,
        ensure_ascii=False,
        indent=2,
        sort_keys=True,
    )
    + "\\n",
    encoding="utf-8",
)


print("=" * 100)
print(
    "BETON IDENTITY v1.2 — "
    "PASS A COMPETITOR-ID UNIVERSE JOIN"
)
print("=" * 100)

print(
    f"BETON events:                    {len(target_events)}"
)
print(
    f"RAW API fixtures:                {len(raw_rows)}"
)
print(
    f"Trusted current:                 {len(trusted)}"
)
print(
    f"Unresolved:                      {len(unresolved)}"
)

print("-" * 100)

print("HISTORICAL IDENTITY GRAPH")
print(
    f"Snapshots before target:         "
    f"{len(historical_snapshots)}"
)
print(
    f"Valid API contexts:              "
    f"{valid_contexts}"
)
print(
    f"Competitor IDs:                  "
    f"{len(historical_graph)}"
)
print(
    f"Unique competitor -> API team:   "
    f"{len(historical_unique)}"
)
print(
    f"Conflicting competitor IDs:      "
    f"{len(historical_conflicts)}"
)

print("-" * 100)
print("A1 — HISTORICAL ONLY")

for key, value in sorted(
    historical_counts.items()
):
    print(
        f"{key:34s}: {value}"
    )

print("-" * 100)
print("A2 — HISTORICAL + CURRENT TRUSTED")

for key, value in sorted(
    expanded_counts.items()
):
    print(
        f"{key:34s}: {value}"
    )

print("-" * 100)
print("EXACT TEAM-PAIR JOINS AFTER EXPANSION")

for row in expanded_rows:

    if row["join_class"] != "EXACT_TEAM_PAIR_UNIQUE":
        continue

    candidate = row["candidates"][0]

    orientation = (
        "DIRECT"
        if (
            row["mapped_home_api_team_id"]
            == str(candidate["home_id"])
            and
            row["mapped_away_api_team_id"]
            == str(candidate["away_id"])
        )
        else "SWAPPED"
    )

    print(
        f'{row["beton_event_id"]} | '
        f'{row["beton_home"]} — '
        f'{row["beton_away"]}'
    )

    print(
        f'    -> {candidate["api_fixture_id"]} | '
        f'{candidate["home_name"]} — '
        f'{candidate["away_name"]} | '
        f'{orientation}'
    )

print("=" * 100)
print(f"REPORT: {OUT}")
print("NO DATABASE WRITES. NO MAPPINGS PROMOTED.")
