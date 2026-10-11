import json
from pathlib import Path

from django.core.management.base import BaseCommand
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsCollectionState,
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)


MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"


class Command(BaseCommand):
    help = (
        "Export high-value prospective matches where "
        "API-Football odds coverage is unsupported."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            default=(
                "/tmp/"
                "magicscore_odds_gap_queue.json"
            ),
        )

        parser.add_argument(
            "--hours-min",
            type=float,
            default=0.5,
        )

        parser.add_argument(
            "--hours-max",
            type=float,
            default=30.0,
        )

        parser.add_argument(
            "--min-confidence",
            type=float,
            default=0.65,
        )

    def handle(self, *args, **options):
        now = timezone.now()

        min_seconds = (
            options["hours_min"]
            * 3600
        )

        max_seconds = (
            options["hours_max"]
            * 3600
        )

        snapshots = list(
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=MODEL_VERSION,
                snapshot_label__iexact=(
                    SNAPSHOT_LABEL
                ),
                kickoff__gt=now,
                confidence__gte=(
                    options["min_confidence"]
                ),
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
                "match__tournament",
                "match__season",
            )
            .order_by(
                "-high_confidence",
                "-confidence",
                "kickoff",
                "id",
            )
        )

        filtered = []

        for snapshot in snapshots:
            seconds = (
                snapshot.kickoff
                - now
            ).total_seconds()

            if (
                seconds < min_seconds
                or seconds > max_seconds
            ):
                continue

            filtered.append(snapshot)

        match_ids = [
            row.match_id
            for row in filtered
        ]

        states = {
            row.match_id: row
            for row in (
                ApiFootballOddsCollectionState.objects
                .filter(
                    match_id__in=match_ids,
                )
            )
        }

        available_ids = set(
            ApiFootballOddsSnapshot.objects
            .filter(
                match_id__in=match_ids,
                available=True,
            )
            .values_list(
                "match_id",
                flat=True,
            )
        )

        rows = []

        for snapshot in filtered:
            state = states.get(
                snapshot.match_id
            )

            if state is None:
                continue

            if (
                state.coverage_supported
                is not False
            ):
                continue

            if (
                snapshot.match_id
                in available_ids
            ):
                continue

            match = snapshot.match

            hours = (
                snapshot.kickoff
                - now
            ).total_seconds() / 3600

            rows.append(
                {
                    "snapshot_id": snapshot.id,
                    "match_id": snapshot.match_id,
                    "api_football_fixture_id": (
                        state.fixture_id
                    ),
                    "kickoff": (
                        snapshot.kickoff
                        .isoformat()
                    ),
                    "hours_to_kickoff": hours,
                    "confidence": (
                        snapshot.confidence
                    ),
                    "high_confidence": (
                        snapshot.high_confidence
                    ),
                    "predicted_outcome": (
                        snapshot.predicted_outcome
                    ),
                    "home_team": (
                        match.home_team.name
                    ),
                    "away_team": (
                        match.away_team.name
                    ),
                    "tournament": (
                        match.tournament.name
                    ),
                    "country_code": (
                        getattr(
                            match.tournament,
                            "country_code",
                            "",
                        )
                        or ""
                    ),
                }
            )

        payload = {
            "schema": (
                "magicscore.odds_gap_queue.v1"
            ),
            "generated_at": (
                now.isoformat()
            ),
            "model_version": MODEL_VERSION,
            "criteria": {
                "api_football_coverage": False,
                "min_confidence": (
                    options[
                        "min_confidence"
                    ]
                ),
                "hours_min": (
                    options["hours_min"]
                ),
                "hours_max": (
                    options["hours_max"]
                ),
            },
            "count": len(rows),
            "rows": rows,
        }

        output = Path(
            options["output"]
        )

        output.write_text(
            json.dumps(
                payload,
                indent=2,
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )

        hc = sum(
            bool(row["high_confidence"])
            for row in rows
        )

        self.stdout.write(
            f"gap candidates: {len(rows)}"
        )

        self.stdout.write(
            f"high confidence: {hc}"
        )

        self.stdout.write(
            f"output: {output}"
        )
