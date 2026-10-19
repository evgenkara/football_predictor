"""Read-only PRO Goals temporal qualification, independent of site/collectors."""
from datetime import date, datetime, time, timedelta, timezone
import json

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q

from football.models import Match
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
        parser.add_argument(
            "--historical-prior",
            action="store_true",
            help="Fit the baseline only from earlier verified FT results; "
                 "use real saved SOS forecasts solely for 21d calibration + 14d test",
        )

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
        if opts["historical_prior"]:
            if rows:
                # This boundary is determined by prospective kickoff dates
                # alone. Historical results are restricted to strictly before
                # the first calibration day, never selected on test outcomes.
                last_day_utc = max(r["kickoff"].astimezone(timezone.utc).date()
                                   for r in rows)
                start_test_day = last_day_utc - timedelta(days=13)
                start_cal_day = start_test_day - timedelta(days=21)
                prior_cutoff = datetime.combine(
                    start_cal_day, time.min, tzinfo=timezone.utc,
                )
                historical_qs = (
                    Match.objects.filter(
                        start_timestamp__lt=prior_cutoff,
                        home_score__isnull=False,
                        away_score__isnull=False,
                        home_score__gte=0,
                        away_score__gte=0,
                    )
                    .filter(Q(status__iexact="FT")
                            | Q(status__iexact="FINISHED"))
                    .order_by("-start_timestamp", "-pk")
                    .values("id", "start_timestamp", "home_score", "away_score")
                    [:50000]
                )
                history = [
                    {"id": match["id"],
                     "kickoff": match["start_timestamp"],
                     "home_score": match["home_score"],
                     "away_score": match["away_score"]}
                    for match in historical_qs
                ]
            else:
                history = []
            output = evaluate_temporal_rows(
                rows, calibration_days=21, test_days=14,
                historical_rows=history,
            )
            label = "PRO GOALS HISTORICAL PRIOR V3: "
        else:
            output = evaluate_temporal_rows(rows)
            label = "PRO GOALS TEMPORAL V2: "
        self.stdout.write(label + json.dumps(
            output, ensure_ascii=False, sort_keys=True, allow_nan=False,
        ))
        self.stdout.write("HTTP=0 DB_WRITES=0 MODEL_PUBLICATION=0")
