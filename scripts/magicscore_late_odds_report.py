#!/usr/bin/env python3

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path


LOG = Path(
    "logs/api_football_odds_runs.jsonl"
)

now = datetime.now(timezone.utc)
cutoff = now - timedelta(hours=24)

runs = []

if LOG.exists():
    for raw in LOG.read_text().splitlines():
        raw = raw.strip()

        if not raw:
            continue

        try:
            row = json.loads(raw)
        except json.JSONDecodeError:
            continue

        started = row.get("started_at")

        if not started:
            continue

        try:
            dt = datetime.fromisoformat(
                started.replace(
                    "Z",
                    "+00:00",
                )
            )
        except ValueError:
            continue

        if dt < cutoff:
            continue

        evidence = row.get(
            "candidate_evidence",
            [],
        )

        if isinstance(evidence, dict):
            evidence = list(
                evidence.values()
            )

        late_items = []

        for item in evidence:
            hours = item.get(
                "hours_to_kickoff"
            )

            if hours is None:
                continue

            if 0.5 <= hours < 6:
                late_items.append(item)

        if late_items:
            runs.append(
                (
                    row,
                    late_items,
                )
            )


attempted = 0
promoted = 0
still_empty = 0
coverage_skipped = 0

strong_attempted = 0
strong_promoted = 0

hc_attempted = 0
hc_promoted = 0


for row, items in runs:
    for item in items:
        outcome = item.get("outcome")

        priority = int(
            item.get(
                "prediction_priority",
                0,
            )
            or 0
        )

        requests = int(
            item.get(
                "requests",
                0,
            )
            or 0
        )

        if requests:
            attempted += 1

            if priority >= 1:
                strong_attempted += 1

            if priority >= 2:
                hc_attempted += 1

        if outcome == "promoted":
            promoted += 1

            if priority >= 1:
                strong_promoted += 1

            if priority >= 2:
                hc_promoted += 1

        elif outcome == "still_empty":
            still_empty += 1

        elif outcome == "coverage_skipped":
            coverage_skipped += 1


def pct(a, b):
    return (
        100.0 * a / b
        if b
        else 0.0
    )


print(
    "=" * 72
)

print(
    "MAGICSCORE LATE ODDS — LAST 24H"
)

print(
    "=" * 72
)

print(
    "runs:",
    len(runs),
)

print(
    "attempted:",
    attempted,
)

print(
    "promoted:",
    promoted,
    f"({pct(promoted, attempted):.1f}%)",
)

print(
    "still empty:",
    still_empty,
)

print(
    "coverage skipped:",
    coverage_skipped,
)

print()

print(
    "STRONG >=0.65:",
    f"{strong_promoted}/{strong_attempted}",
    f"({pct(strong_promoted, strong_attempted):.1f}%)",
)

print(
    "HC:",
    f"{hc_promoted}/{hc_attempted}",
    f"({pct(hc_promoted, hc_attempted):.1f}%)",
)

print(
    "=" * 72
)
