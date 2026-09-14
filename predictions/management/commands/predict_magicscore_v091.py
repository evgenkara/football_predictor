"""Run a read-only, pre-kickoff Magicscore v0.9.1 prediction."""

from datetime import timezone as datetime_timezone

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from predictions.services.magicscore_v091.predictor import MagicscoreV091Predictor


class Command(BaseCommand):
    help = "Dry-run a frozen Magicscore 1X2 v0.9.1 prediction"

    def add_arguments(self, parser):
        parser.add_argument("--match-id", required=True, type=int)
        parser.add_argument("--artifact-dir", required=True)
        parser.add_argument("--as-of")

    def handle(self, *args, **options):
        try:
            match = Match.objects.select_related("home_team", "away_team", "tournament").get(
                pk=options["match_id"]
            )
        except Match.DoesNotExist as exc:
            raise CommandError("Target match does not exist") from exc

        if options.get("as_of"):
            as_of = parse_datetime(options["as_of"])
            if as_of is None or as_of.tzinfo is None:
                raise CommandError("--as-of must be an ISO timezone-aware timestamp")
            as_of = as_of.astimezone(datetime_timezone.utc)
        else:
            as_of = timezone.now()
        if as_of >= match.start_timestamp:
            raise CommandError("--as-of must be strictly before target kickoff")

        try:
            result = MagicscoreV091Predictor(options["artifact_dir"]).predict(match, as_of)
        except (FileNotFoundError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(f"Teams: {match.home_team.name} vs {match.away_team.name}")
        self.stdout.write(f"Kickoff: {match.start_timestamp.isoformat()}")
        self.stdout.write(f"As of: {as_of.isoformat()}")
        for key, label in (
            ("attack_defense", "Attack/Defense"),
            ("sos_poisson", "SOS Poisson"),
            ("direct", "Direct 1X2"),
        ):
            value = result[key]
            self.stdout.write(
                f"{label}: H={value['p_home']:.6f} D={value['p_draw']:.6f} A={value['p_away']:.6f}"
            )
        self.stdout.write(
            f"Final: H={result['p_home']:.6f} D={result['p_draw']:.6f} A={result['p_away']:.6f}"
        )
        self.stdout.write(f"Predicted: {result['predicted_outcome']}")
        self.stdout.write(f"Confidence: {result['confidence']:.6f}")
        self.stdout.write(
            f"HIGH CONFIDENCE: {'yes' if result['high_confidence'] else 'no'}"
        )
        self.stdout.write(f"Model: {result['model_version']}")
