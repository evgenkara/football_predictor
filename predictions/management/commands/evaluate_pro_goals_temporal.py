"""Read-only PRO Goals temporal qualification, independent of site/collectors."""
from datetime import date
import json

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q

from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from predictions.services.pro_goal_temporal_validation import evaluate_temporal_rows


class Command(BaseCommand):
    help = (
        "Read-only train/calibration/untouched temporal holdout for SOS goal "
        "markets, leagues and exact score; never publishes a model."
    )

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=50000)
        parser.add_argument("--through", help="Optional max UTC kickoff date YYYY-MM-DD")

    def handle(self, *args, **opts):
        if not 1 <= opts["limit"] <= 150000:
            raise CommandError("--limit must be 1..150000")
        queryset = MagicscorePredictionSnapshot.objects.filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
            settled=True, settlement_status="SETTLED",
            home_score__isnull=False, away_score__isnull=False,
            kickoff=F("match__start_timestamp"),
            generated_at__lt=F("kickoff"),
            data_cutoff__lt=F("kickoff"),
            data_cutoff__lte=F("generated_at"),
            artifact_fit_cutoff__lte=F("generated_at"),
        ).filter(
            Q(match__status__iexact="FT")
            | Q(match__status__iexact="FINISHED")
        )
        if opts["through"]:
            try:
                max_date = date.fromisoformat(opts["through"])
            except ValueError as error:
                raise CommandError("--through must be YYYY-MM-DD") from error
            queryset = queryset.filter(kickoff__date__lte=max_date)
        fields = (
            "id", "kickoff", "p_home", "p_draw", "p_away",
            "sos_lambda_home", "sos_lambda_away", "home_score", "away_score",
            "match__home_score", "match__away_score", "match__tournament_id",
        )
        # Read the broadest available recent history, never a random slice.
        rows = [
            r for r in queryset.order_by("-kickoff", "-pk")
            .values(*fields)[:opts["limit"]]
            if r["home_score"] == r["match__home_score"]
            and r["away_score"] == r["match__away_score"]
            and r["home_score"] >= 0 and r["away_score"] >= 0
        ]
        output = evaluate_temporal_rows(rows)
        self.stdout.write("PRO GOALS TEMPORAL V2: " + json.dumps(
            output, ensure_ascii=False, sort_keys=True, allow_nan=False,
        ))
        self.stdout.write("HTTP=0 DB_WRITES=0 MODEL_PUBLICATION=0")
