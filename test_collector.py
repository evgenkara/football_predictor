import os

import django


os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

django.setup()


from football.services.collector import HistoricalCollector


collector = HistoricalCollector()

match = collector.collect_event(
    14083238
)

print("=" * 70)
print("MATCH SAVED")
print("Database ID:", match.id)
print("Sofascore ID:", match.sofascore_id)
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
print(
    "Tournament:",
    match.tournament.name,
)
print(
    "Season:",
    match.season.name if match.season else None,
)

print(
    "Raw data:",
    match.raw_data_items.count(),
)