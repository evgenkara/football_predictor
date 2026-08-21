import os

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from datetime import datetime, timezone

from football.models import Team
from football.services.features import TeamFeatureBuilder


TEAM_ID = 2829

BEFORE = datetime(
    2026,
    8,
    1,
    16,
    0,
    0,
    tzinfo=timezone.utc,
)


team = Team.objects.get(
    sofascore_id=TEAM_ID
)

builder = TeamFeatureBuilder(
    team=team,
    before=BEFORE,
)

features = builder.build()


print("=" * 70)
print("TEAM FEATURES 3.0")
print("=" * 70)

print()
print("TEAM:", features["team_name"])

for mode in (
    "overall",
    "home",
    "away",
):
    print()
    print("=" * 70)
    print(mode.upper())
    print("=" * 70)

    for window in (
        "last_5",
        "last_10",
        "last_20",
    ):
        data = features[mode][window]

        print()
        print(window)
        print("-" * 70)

        print(
            "matches:",
            data["matches"],
        )

        form = data["form"]
        goals = data["goals"]
        derived = data["derived"]

        print(
            "PPM:",
            form["points_per_match"],
        )

        print(
            "win rate:",
            form["win_rate"],
        )

        print(
            "goals for avg:",
            goals["goals_for_avg"],
        )

        print(
            "goals against avg:",
            goals["goals_against_avg"],
        )

        print(
            "xG:",
            data["statistics"]
            ["expected_goals"]["avg"],
        )

        print(
            "possession:",
            derived["possession"],
        )

        print(
            "shot accuracy:",
            derived["shot_accuracy"],
        )

        print(
            "pass accuracy:",
            derived["pass_accuracy"],
        )