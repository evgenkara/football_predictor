import os

import django


os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

django.setup()


from football.services.collector import (
    HistoricalCollector,
)


collector = HistoricalCollector()

match = collector.collect_event(
    16641162
)

print()
print("=" * 70)
print("MATCH SAVED")
print("=" * 70)

print(
    "Database ID:",
    match.id,
)

print(
    "Sofascore ID:",
    match.sofascore_id,
)

print(
    "Match:",
    match.home_team.name,
    "-",
    match.away_team.name,
)

print(
    "Score:",
    match.home_score,
    ":",
    match.away_score,
)

print()
print("RAW DATA:")

for raw in match.raw_data_items.all():
    print(
        " -",
        raw.data_type,
    )
    