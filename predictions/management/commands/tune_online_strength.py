import numpy as np

from django.core.management.base import BaseCommand
from sklearn.metrics import log_loss

from football.models import Match
from football.services.online_strength import (
    OnlineStrengthPredictor,
)


LEARNING_RATES = [
    0.01,
    0.02,
    0.03,
    0.05,
    0.08,
]

CLASSES = [
    "A",
    "D",
    "H",
]


class Command(BaseCommand):

    help = "Tune online attack/defence strength model"

    def add_arguments(
        self,
        parser,
    ):

        parser.add_argument(
            "--tournament",
            type=int,
            required=True,
        )

        parser.add_argument(
            "--season",
            type=int,
            required=True,
        )

    def handle(
        self,
        *args,
        **options,
    ):

        tournament_id = (
            options["tournament"]
        )

        season_id = (
            options["season"]
        )

        target_matches = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                season__sofascore_id=(
                    season_id
                ),
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .select_related(
                "home_team",
                "away_team",
            )
            .order_by(
                "start_timestamp"
            )
        )

        first_match = (
            target_matches[0]
        )

        # Everything before target season
        # is bootstrap history.
        history = list(
            Match.objects
            .filter(
                tournament__sofascore_id=(
                    tournament_id
                ),
                status="finished",
                start_timestamp__lt=(
                    first_match.start_timestamp
                ),
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .order_by(
                "start_timestamp"
            )
        )

        actual = []

        predictions = {
            lr: []
            for lr in LEARNING_RATES
        }

        models = {
            lr: OnlineStrengthPredictor(
                learning_rate=lr
            )
            for lr in LEARNING_RATES
        }

        # =========================================
        # BOOTSTRAP
        # =========================================

        for match in history:

            for model in models.values():

                model.update(
                    match.home_team_id,
                    match.away_team_id,
                    match.home_score,
                    match.away_score,
                )

        self.stdout.write(
            f"Bootstrap matches: "
            f"{len(history)}"
        )

        # =========================================
        # TARGET SEASON
        # =========================================

        for index, match in enumerate(
            target_matches,
            start=1,
        ):

            if (
                match.home_score
                > match.away_score
            ):
                label = "H"

            elif (
                match.home_score
                < match.away_score
            ):
                label = "A"

            else:
                label = "D"

            actual.append(label)

            for lr, model in models.items():

                # Prediction BEFORE update.
                result = model.predict(
                    match.home_team_id,
                    match.away_team_id,
                )

                predictions[lr].append([
                    result["p_away"],
                    result["p_draw"],
                    result["p_home"],
                ])

                # Update only AFTER prediction.
                model.update(
                    match.home_team_id,
                    match.away_team_id,
                    match.home_score,
                    match.away_score,
                )

            if index % 50 == 0:
                self.stdout.write(
                    f"Processed "
                    f"{index}/"
                    f"{len(target_matches)}"
                )

        # =========================================
        # RESULTS
        # =========================================

        self.stdout.write("")
        self.stdout.write(
            "=" * 64
        )

        self.stdout.write(
            "ONLINE STRENGTH TUNING"
        )

        self.stdout.write(
            "=" * 64
        )

        self.stdout.write(
            f"{'LR':>10s} "
            f"{'LOGLOSS':>12s}"
        )

        self.stdout.write(
            "-" * 64
        )

        best_lr = None
        best_loss = float("inf")

        for lr in LEARNING_RATES:

            loss = log_loss(
                actual,
                np.asarray(
                    predictions[lr]
                ),
                labels=CLASSES,
            )

            self.stdout.write(
                f"{lr:10.3f} "
                f"{loss:12.4f}"
            )

            if loss < best_loss:
                best_loss = loss
                best_lr = lr

        self.stdout.write("")

        self.stdout.write(
            f"BEST LR: "
            f"{best_lr:.3f}"
        )

        self.stdout.write(
            f"BEST LOG LOSS: "
            f"{best_loss:.4f}"
        )
