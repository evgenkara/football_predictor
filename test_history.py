import os

import django

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

django.setup()

from football.models import Match, Team
from football.services.history import TeamMatchHistory


team = Team.objects.get(
    sofascore_id=2829
)

target_match = (
    Match.objects
    .filter(
        home_team=team
    )
    .order_by("start_timestamp")
    .last()
)

print("=" * 80)
print("TEAM:", team.name)
print("TARGET MATCH:", target_match)
print(
    "TARGET DATE:",
    target_match.start_timestamp,
)
print("=" * 80)

history = TeamMatchHistory(team)

matches = history.last_5(
    before=target_match.start_timestamp
)

print()
print("PREVIOUS MATCHES:")
print("-" * 80)

for match in matches:

    if match.home_team_id == team.id:
        team_score = match.home_score
        opponent_score = match.away_score
        opponent = match.away_team.name
        venue = "HOME"

    else:
        team_score = match.away_score
        opponent_score = match.home_score
        opponent = match.home_team.name
        venue = "AWAY"

    print(
        match.start_timestamp,
        "|",
        venue,
        "|",
        opponent,
        "|",
        team_score,
        ":",
        opponent_score,
        "|",
        match.tournament.name,
    )

print()
print("=" * 80)
print("COUNT:", len(matches))
print("=" * 80)