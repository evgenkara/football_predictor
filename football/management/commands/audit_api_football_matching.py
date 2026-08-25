import re
import unicodedata

from datetime import timedelta
from difflib import SequenceMatcher

from django.core.management.base import (
    BaseCommand,
)

from football.models import (
    Match,
    Season,
)

from data_collector.api_football.client import (
    ApiFootballClient,
)


API_LEAGUE_ID = 140
API_SEASON = 2024

SOFA_SEASON_ID = 61643


def normalize_name(
    value,
):

    value = (
        unicodedata
        .normalize(
            "NFKD",
            value or "",
        )
        .encode(
            "ascii",
            "ignore",
        )
        .decode(
            "ascii"
        )
        .lower()
    )

    replacements = {
        "athletic club":
            "athletic bilbao",

        "atletico madrid":
            "atletico madrid",

        "real betis":
            "real betis",

        "deportivo alaves":
            "alaves",

        "rcd espanyol":
            "espanyol",

        "espanyol barcelona":
            "espanyol",
    }

    if value in replacements:
        value = replacements[value]

    value = re.sub(
        r"\b(fc|cf|rcd|rc|cd|ud|ca)\b",
        " ",
        value,
    )

    value = re.sub(
        r"[^a-z0-9]+",
        " ",
        value,
    )

    return " ".join(
        value.split()
    )


def similarity(
    a,
    b,
):

    return SequenceMatcher(
        None,
        normalize_name(a),
        normalize_name(b),
    ).ratio()


class Command(BaseCommand):

    help = (
        "Dry-run API-Football "
        "to existing LaLiga match mapping"
    )

    def handle(
        self,
        *args,
        **options,
    ):

        season = (
            Season.objects
            .get(
                sofascore_id=(
                    SOFA_SEASON_ID
                )
            )
        )

        local_matches = list(
            Match.objects
            .filter(
                season=season,
                status="finished",
            )
            .select_related(
                "home_team",
                "away_team",
            )
        )

        self.stdout.write(
            f"Local matches: "
            f"{len(local_matches)}"
        )

        client = (
            ApiFootballClient()
        )

        try:

            data = (
                client.get_fixtures(
                    league_id=(
                        API_LEAGUE_ID
                    ),
                    season=(
                        API_SEASON
                    ),
                )
            )

        finally:

            client.close()

        api_matches = (
            data.get(
                "response",
                [],
            )
        )

        self.stdout.write(
            f"API matches: "
            f"{len(api_matches)}"
        )

        matched = []
        unmatched = []
        ambiguous = []

        used_local_ids = set()

        for row in api_matches:

            fixture = (
                row["fixture"]
            )

            teams = (
                row["teams"]
            )

            fixture_id = (
                fixture["id"]
            )

            kickoff = (
                fixture["date"]
            )

            from django.utils.dateparse import (
                parse_datetime,
            )

            kickoff = (
                parse_datetime(
                    kickoff
                )
            )

            api_home = (
                teams[
                    "home"
                ]["name"]
            )

            api_away = (
                teams[
                    "away"
                ]["name"]
            )

            # ==========================================
            # PASS 1 — normal matching
            # ==========================================

            candidates = []

            match_method = "normal"

            for match in local_matches:

                diff = abs(
                    (
                        match.start_timestamp
                        - kickoff
                    ).total_seconds()
                )

                # Normal provider difference:
                # maximum 15 minutes.
                if diff > 900:
                    continue

                home_score = (
                    similarity(
                        api_home,
                        match.home_team.name,
                    )
                )

                away_score = (
                    similarity(
                        api_away,
                        match.away_team.name,
                    )
                )

                if (
                    home_score < 0.45
                    or
                    away_score < 0.45
                ):
                    continue

                score = (
                    home_score
                    + away_score
                    + (
                        1
                        - diff / 900
                    )
                )

                candidates.append(
                    (
                        score,
                        diff,
                        home_score,
                        away_score,
                        match,
                    )
                )


            # ==========================================
            # PASS 2 — timezone / DST fallback
            #
            # API-Football occasionally differs by
            # exactly one hour around DST transitions.
            #
            # We DO NOT change canonical kickoff.
            # We only allow matching when both team
            # names are extremely strong matches.
            # ==========================================

            if not candidates:

                match_method = "dst_1h"

                for match in local_matches:

                    diff = abs(
                        (
                            match.start_timestamp
                            - kickoff
                        ).total_seconds()
                    )

                    # Approximately exactly one hour.
                    if not (
                        3300
                        <= diff
                        <= 3900
                    ):
                        continue

                    # Same UTC calendar date.
                    if (
                        match.start_timestamp.date()
                        != kickoff.date()
                    ):
                        continue

                    home_score = (
                        similarity(
                            api_home,
                            match.home_team.name,
                        )
                    )

                    away_score = (
                        similarity(
                            api_away,
                            match.away_team.name,
                        )
                    )

                    # Much stricter than normal matching.
                    if (
                        home_score < 0.90
                        or
                        away_score < 0.90
                    ):
                        continue

                    score = (
                        home_score
                        + away_score
                    )

                    candidates.append(
                        (
                            score,
                            diff,
                            home_score,
                            away_score,
                            match,
                        )
                    )

            candidates.sort(
                key=lambda x:
                    x[0],
                reverse=True,
            )

            if not candidates:

                unmatched.append({
                    "api_id":
                        fixture_id,

                    "kickoff":
                        kickoff,

                    "home":
                        api_home,

                    "away":
                        api_away,
                })

                continue

            best = candidates[0]

            if (
                len(candidates) > 1
                and
                (
                    best[0]
                    - candidates[1][0]
                ) < 0.20
            ):

                ambiguous.append({
                    "api_id":
                        fixture_id,

                    "api":
                        (
                            f"{api_home} - "
                            f"{api_away}"
                        ),

                    "candidate_1":
                        str(
                            best[4]
                        ),

                    "candidate_2":
                        str(
                            candidates[
                                1
                            ][4]
                        ),

                    "score_1":
                        best[0],

                    "score_2":
                        candidates[
                            1
                        ][0],
                })

                continue

            match = best[4]

            if (
                match.id
                in used_local_ids
            ):

                ambiguous.append({
                    "api_id":
                        fixture_id,

                    "api":
                        (
                            f"{api_home} - "
                            f"{api_away}"
                        ),

                    "candidate_1":
                        str(match),

                    "candidate_2":
                        "LOCAL MATCH "
                        "ALREADY USED",

                    "score_1":
                        best[0],

                    "score_2":
                        0,
                })

                continue

            used_local_ids.add(
                match.id
            )

            matched.append({
                "api_id":
                    fixture_id,

                "local_id":
                    match.id,

                "api_home_id":
                    teams[
                        "home"
                    ]["id"],

                "api_away_id":
                    teams[
                        "away"
                    ]["id"],

                "home_score":
                    best[2],

                "away_score":
                    best[3],

                "time_diff":
                    best[1],

                "method":
                    match_method,

                "local":
                    match,
            })

        self.stdout.write("")
        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            "MATCHING RESULT"
        )

        self.stdout.write(
            "=" * 90
        )

        self.stdout.write(
            f"Matched:   "
            f"{len(matched)}"
        )

        self.stdout.write(
            f"Unmatched: "
            f"{len(unmatched)}"
        )

        self.stdout.write(
            f"Ambiguous: "
            f"{len(ambiguous)}"
        )

        weak = [
            row
            for row in matched
            if (
                row["home_score"]
                < 0.75
                or
                row["away_score"]
                < 0.75
            )
        ]

        dst_matches = [
            row
            for row in matched
            if row["method"] == "dst_1h"
        ]

        self.stdout.write(
            f"Weak name matches: "
            f"{len(weak)}"
        )

        self.stdout.write(
            f"DST/timezone fallbacks: "
            f"{len(dst_matches)}"
        )

        self.stdout.write("")
        self.stdout.write(
            "DST / TIMEZONE FALLBACKS"
        )

        self.stdout.write(
            "-" * 90
        )

        for row in dst_matches:

            self.stdout.write(
                f"API {row['api_id']} "
                f"-> local "
                f"{row['local_id']} | "
                f"{row['local']} | "
                f"home={row['home_score']:.3f} "
                f"away={row['away_score']:.3f} "
                f"time={row['time_diff']:.0f}s"
            )

        self.stdout.write("")
        self.stdout.write(
            "WEAK MATCHES"
        )

        self.stdout.write(
            "-" * 90
        )

        for row in weak[:30]:

            self.stdout.write(
                f"API {row['api_id']} "
                f"-> local "
                f"{row['local_id']} | "
                f"{row['local']} | "
                f"home={row['home_score']:.3f} "
                f"away={row['away_score']:.3f} "
                f"time={row['time_diff']:.0f}s"
            )

        self.stdout.write("")
        self.stdout.write(
            "UNMATCHED"
        )

        self.stdout.write(
            "-" * 90
        )

        for row in unmatched:

            self.stdout.write(
                f"{row['api_id']} | "
                f"{row['kickoff']} | "
                f"{row['home']} - "
                f"{row['away']}"
            )

        self.stdout.write("")
        self.stdout.write(
            "AMBIGUOUS"
        )

        self.stdout.write(
            "-" * 90
        )

        for row in ambiguous:

            self.stdout.write(
                f"API {row['api_id']} | "
                f"{row['api']} | "
                f"{row['candidate_1']} "
                f"({row['score_1']:.3f}) | "
                f"{row['candidate_2']} "
                f"({row['score_2']:.3f})"
            )
