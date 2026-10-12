"""Audit and optionally repair stale EMPTY API-Football stats.

Run in a Django shell: python manage.py shell < this_file.py
Set APPLY=1 to requeue up to REPAIR_LIMIT valid rows and run targeted normalizer.
No provider HTTP requests. Default mode makes no DB writes.
"""
from __future__ import annotations

import os
from collections import Counter, defaultdict

from django.core.management import call_command, get_commands, load_command_class
from django.db import transaction
from django.db.models import F

from football.models import ExternalTeamId, MatchStatistics, RawMatchData

APPLY = os.environ.get("APPLY") == "1"
LIMIT = max(1, min(int(os.environ.get("REPAIR_LIMIT", "40")), 200))
PROVIDER = "api_football"
EMPTY = RawMatchData.NormalizationStatus.EMPTY
PENDING = RawMatchData.NormalizationStatus.PENDING

rows = list(
    RawMatchData.objects.filter(
        provider=PROVIDER,
        data_type=RawMatchData.DataType.STATISTICS,
        normalization_status=EMPTY,
        normalized_at__isnull=False,
        fetched_at__gt=F("normalized_at"),
    ).select_related("match").order_by("id")
)

team_ids = {tid for raw in rows for tid in (raw.match.home_team_id, raw.match.away_team_id)}
team_maps = defaultdict(set)
for tid, external in ExternalTeamId.objects.filter(
    provider=PROVIDER, team_id__in=team_ids
).values_list("team_id", "external_id"):
    team_maps[tid].add(str(external))

existing_normalized = set(
    MatchStatistics.objects.filter(
        provider=PROVIDER,
        match_id__in=[r.match_id for r in rows],
    ).values_list("match_id", flat=True)
)


def is_populated(stats):
    return isinstance(stats, list) and any(
        isinstance(item, dict)
        and item.get("value") is not None
        and str(item.get("value")).strip().lower() not in ("", "null", "none", "n/a", "-")
        for item in stats
    )


def classify(raw):
    data = raw.data if isinstance(raw.data, dict) else {}
    response = data.get("response")
    if not isinstance(response, list) or len(response) != 2:
        return "NO_TWO_TEAM_BLOCKS"
    if not all(isinstance(block, dict) for block in response):
        return "MALFORMED_BLOCK"
    if not all(is_populated(block.get("statistics")) for block in response):
        return "NO_TWO_SIDED_STATS"
    if raw.match.status != "finished":
        return "NOT_FINISHED"
    home_ids = team_maps.get(raw.match.home_team_id, set())
    away_ids = team_maps.get(raw.match.away_team_id, set())
    if len(home_ids) != 1 or len(away_ids) != 1 or home_ids == away_ids:
        return "AMBIGUOUS_TEAM_MAPPING"
    actual_ids = {
        str(block.get("team", {}).get("id"))
        for block in response
        if isinstance(block.get("team"), dict)
    }
    if actual_ids != (home_ids | away_ids):
        return "TEAM_ID_MISMATCH"
    if raw.match_id in existing_normalized:
        return "ALREADY_NORMALIZED"
    return "REPAIRABLE"


counts = Counter()
eligible = []
examples = defaultdict(list)
for raw in rows:
    category = classify(raw)
    counts[category] += 1
    if len(examples[category]) < 6:
        examples[category].append(raw.match_id)
    if category == "REPAIRABLE":
        eligible.append(raw.id)

print("=" * 80)
print("API-FOOTBALL STALE EMPTY RECOVERY AUDIT")
print("STALE EMPTY TOTAL:", len(rows))
for cat, n in counts.most_common():
    print(f"{cat:26} {n:5d} sample={examples[cat]}")
print("Repairable total:", len(eligible))
print("Mode:", "APPLY (DB status writes + targeted normalization)" if APPLY else "READ ONLY")

if not APPLY:
    print("To repair at most 40 eligible rows: APPLY=1 python manage.py shell < script")
else:
    # The prior targeted --match-id patch must be present; bail BEFORE any writes if missing.
    name = "normalize_api_football_global"
    app_label = get_commands().get(name)
    if not app_label:
        raise RuntimeError(f"Django command not installed: {name}")
    command = load_command_class(app_label, name)
    parser = command.create_parser("manage.py", name)
    if not any("--match-id" in a.option_strings for a in parser._actions):
        raise RuntimeError("Targeted normalizer --match-id is missing. No writes performed.")

    chosen = eligible[:LIMIT]
    if not chosen:
        print("Nothing safe to requeue.")
    else:
        selected_match_ids = []
        with transaction.atomic():
            locked_rows = list(
                RawMatchData.objects.select_for_update().select_related("match")
                .filter(id__in=chosen, normalization_status=EMPTY,
                        normalized_at__isnull=False, fetched_at__gt=F("normalized_at"))
            )
            for raw in locked_rows:
                if classify(raw) != "REPAIRABLE":
                    continue
                raw.normalization_status = PENDING
                raw.normalized_at = None
                raw.normalization_error = ""
                raw.save(update_fields=[
                    "normalization_status", "normalized_at",
                    "normalization_error", "updated_at",
                ])
                selected_match_ids.append(raw.match_id)
        print("REQUEUED:", len(selected_match_ids), "matches:", selected_match_ids)
        if selected_match_ids:
            call_command(name, match_id=selected_match_ids, limit=len(selected_match_ids))
            statuses = Counter(
                RawMatchData.objects.filter(
                    provider=PROVIDER, match_id__in=selected_match_ids,
                    data_type=RawMatchData.DataType.STATISTICS
                ).values_list("normalization_status", flat=True)
            )
            print("FINAL RAW STATUSES:", dict(statuses))
            print("NORMALIZED ROWS:", MatchStatistics.objects.filter(
                provider=PROVIDER, match_id__in=selected_match_ids
            ).count())
