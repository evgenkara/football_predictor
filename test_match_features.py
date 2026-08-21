import os

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django

django.setup()

from football.models import Match
from football.services.match_features import (
    MatchFeatureBuilder,
)


match = Match.objects.get(
    sofascore_id=14083238
)

features = MatchFeatureBuilder(
    match
).build()


print("=" * 70)
print("MATCH FEATURES")
print("=" * 70)

print(
    f"{features['home_team']} - "
    f"{features['away_team']}"
)

print(
    f"Sofascore ID: {features['sofascore_id']}"
)

print()


for window in ("last_5", "last_10", "last_20"):

    print("=" * 70)
    print(window.upper())
    print("=" * 70)

    home = features["home"]["overall"][window]
    away = features["away"]["overall"][window]
    diff = features["difference"]["overall"][window]

    print()
    print("HOME")
    print("-" * 70)

    print(
        "PPM:",
        home["form"]["points_per_match"],
    )

    print(
        "Win rate:",
        home["form"]["win_rate"],
    )

    print(
        "Goals for:",
        home["goals"]["goals_for_avg"],
    )

    print(
        "Goals against:",
        home["goals"]["goals_against_avg"],
    )

    print(
        "xG:",
        home["xg"],
    )

    print(
        "Possession:",
        home["possession"],
    )

    print()
    print("AWAY")
    print("-" * 70)

    print(
        "PPM:",
        away["form"]["points_per_match"],
    )

    print(
        "Win rate:",
        away["form"]["win_rate"],
    )

    print(
        "Goals for:",
        away["goals"]["goals_for_avg"],
    )

    print(
        "Goals against:",
        away["goals"]["goals_against_avg"],
    )

    print(
        "xG:",
        away["xg"],
    )

    print(
        "Possession:",
        away["possession"],
    )

    print()
    print("DIFFERENCE: HOME - AWAY")
    print("-" * 70)

    print(
        "PPM:",
        diff.get("form", {}).get(
            "points_per_match"
        ),
    )

    print(
        "Win rate:",
        diff.get("form", {}).get(
            "win_rate"
        ),
    )

    print(
        "Goals for:",
        diff.get("goals", {}).get(
            "goals_for_avg"
        ),
    )

    print(
        "Goals against:",
        diff.get("goals", {}).get(
            "goals_against_avg"
        ),
    )

    print(
        "xG:",
        diff.get("xg"),
    )

    print(
        "Possession:",
        diff.get("possession"),
    )
    