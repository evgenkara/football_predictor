"""Persist immutable, prospective Magicscore v0.9.1 predictions."""

import hashlib
from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from football.models import Match
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.magicscore_v091.constants import (
    ATTACK_DEFENSE_WEIGHT,
    DIRECT_1X2_WEIGHT,
    HIGH_CONFIDENCE_THRESHOLD,
    MODEL_VERSION,
    PROVIDER,
    SOS_POISSON_WEIGHT,
)
from predictions.services.magicscore_v091.predictor import MagicscoreV091Predictor


UPCOMING_STATUSES = ("scheduled", "not_started", "upcoming")


class Command(BaseCommand):
    help = "Record immutable prospective Magicscore 1X2 v0.9.1 predictions"

    def add_arguments(self, parser):
        parser.add_argument("--artifact-dir", required=True)
        parser.add_argument("--match-id", type=int)
        parser.add_argument("--hours-ahead", type=float, default=24.0)
        parser.add_argument("--snapshot-label", default="PROSPECTIVE")

    def handle(self, *args, **options):
        snapshot_label = options["snapshot_label"].strip()
        if not snapshot_label:
            raise CommandError("--snapshot-label cannot be empty")
        if len(snapshot_label) > 32:
            raise CommandError("--snapshot-label cannot exceed 32 characters")

        now = timezone.now()
        match_id = options.get("match_id")
        if match_id is not None:
            try:
                matches = [
                    Match.objects.select_related(
                        "home_team", "away_team", "tournament"
                    ).get(pk=match_id)
                ]
            except Match.DoesNotExist as exc:
                raise CommandError("Target match does not exist") from exc
            if matches[0].start_timestamp <= now:
                raise CommandError("Target kickoff must be strictly in the future")
            invocation_mode = "single"
        else:
            hours_ahead = options["hours_ahead"]
            if hours_ahead <= 0:
                raise CommandError("--hours-ahead must be greater than zero")
            matches = Match.objects.select_related(
                "home_team", "away_team", "tournament"
            ).filter(
                status__in=UPCOMING_STATUSES,
                start_timestamp__gt=now,
                start_timestamp__lte=now + timedelta(hours=hours_ahead),
            ).order_by("start_timestamp", "pk")
            invocation_mode = "batch"

        try:
            predictor = MagicscoreV091Predictor(options["artifact_dir"])
            artifact_fit_cutoff = parse_datetime(predictor.manifest["fit_cutoff"])
            if artifact_fit_cutoff is None or timezone.is_naive(artifact_fit_cutoff):
                raise ValueError("Artifact fit_cutoff must be timezone-aware")
            manifest_path = predictor.artifact_dir / "manifest.json"
            manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        for match in matches:
            lookup = {
                "match": match,
                "model_version": MODEL_VERSION,
                "snapshot_label": snapshot_label,
            }
            if MagicscorePredictionSnapshot.objects.filter(**lookup).exists():
                self.stdout.write(f"SKIP_EXISTING match={match.pk}")
                continue

            as_of = timezone.now()
            if as_of >= match.start_timestamp:
                self.stdout.write(
                    self.style.WARNING(f"SKIP match={match.pk} reason=kickoff_not_future")
                )
                continue
            try:
                result = predictor.predict(match, as_of)
            except ValueError as exc:
                self.stdout.write(
                    self.style.WARNING(f"SKIP match={match.pk} reason={exc}")
                )
                continue
            if result.get("model_version") != MODEL_VERSION:
                raise CommandError("Predictor returned an unexpected model version")

            predictor_metadata = result.get("metadata", {})
            metadata = {
                "artifact": {
                    "directory_identity": predictor.artifact_dir.name,
                    "manifest_sha256": manifest_sha256,
                    "file_sha256": predictor.manifest.get("sha256", {}),
                },
                "feature_cutoff_rule": predictor_metadata.get("feature_cutoff_rule"),
                "provider": PROVIDER,
                "frozen_ensemble_weights": {
                    "attack_defense": ATTACK_DEFENSE_WEIGHT,
                    "sos_poisson": SOS_POISSON_WEIGHT,
                    "direct_1x2": DIRECT_1X2_WEIGHT,
                },
                "command_invocation_mode": invocation_mode,
                "predictor_metadata": predictor_metadata,
            }
            attack_defense = result["attack_defense"]
            sos_poisson = result["sos_poisson"]
            direct = result["direct"]
            values = {
                **lookup,
                "model_version": result["model_version"],
                "kickoff": match.start_timestamp,
                "generated_at": as_of,
                "data_cutoff": as_of,
                "artifact_fit_cutoff": artifact_fit_cutoff,
                "p_home": result["p_home"],
                "p_draw": result["p_draw"],
                "p_away": result["p_away"],
                "predicted_outcome": result["predicted_outcome"],
                "confidence": result["confidence"],
                "high_confidence": result["high_confidence"],
                "hc_threshold": HIGH_CONFIDENCE_THRESHOLD,
                "ad_p_home": attack_defense["p_home"],
                "ad_p_draw": attack_defense["p_draw"],
                "ad_p_away": attack_defense["p_away"],
                "ad_lambda_home": attack_defense["lambda_home"],
                "ad_lambda_away": attack_defense["lambda_away"],
                "sos_p_home": sos_poisson["p_home"],
                "sos_p_draw": sos_poisson["p_draw"],
                "sos_p_away": sos_poisson["p_away"],
                "sos_lambda_home": sos_poisson["lambda_home"],
                "sos_lambda_away": sos_poisson["lambda_away"],
                "direct_p_home": direct["p_home"],
                "direct_p_draw": direct["p_draw"],
                "direct_p_away": direct["p_away"],
                "metadata": metadata,
            }
            try:
                with transaction.atomic():
                    snapshot = MagicscorePredictionSnapshot.objects.create(**values)
            except IntegrityError:
                if MagicscorePredictionSnapshot.objects.filter(**lookup).exists():
                    self.stdout.write(f"SKIP_EXISTING match={match.pk}")
                    continue
                raise
            self.stdout.write(
                self.style.SUCCESS(f"RECORDED match={match.pk} snapshot={snapshot.pk}")
            )
