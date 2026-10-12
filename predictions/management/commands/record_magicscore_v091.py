"""Persist immutable, prospective Magicscore v0.9.1 predictions."""

import hashlib
import time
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
        parser.add_argument(
            "--min-hours-ahead",
            type=float,
            default=0.0,
            help="Exclude matches closer than this many hours; default preserves legacy behavior.",
        )
        parser.add_argument("--snapshot-label", default="PROSPECTIVE")
        parser.add_argument(
            "--benchmark",
            action="store_true",
            help="Compare legacy and batch inference without writing snapshots",
        )
        parser.add_argument("--benchmark-limit", type=int, default=10)

    def handle(self, *args, **options):
        snapshot_label = options["snapshot_label"].strip()
        if not snapshot_label:
            raise CommandError("--snapshot-label cannot be empty")
        if len(snapshot_label) > 32:
            raise CommandError("--snapshot-label cannot exceed 32 characters")

        started = time.perf_counter()
        batch_as_of = timezone.now()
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
            if matches[0].start_timestamp <= batch_as_of:
                raise CommandError("Target kickoff must be strictly in the future")
            invocation_mode = "single"
        else:
            hours_ahead = options["hours_ahead"]
            min_hours_ahead = options["min_hours_ahead"]

            if hours_ahead <= 0:
                raise CommandError("--hours-ahead must be greater than zero")

            if min_hours_ahead < 0:
                raise CommandError("--min-hours-ahead cannot be negative")

            if min_hours_ahead >= hours_ahead:
                raise CommandError(
                    "--min-hours-ahead must be less than --hours-ahead"
                )

            matches = list(
                Match.objects.select_related(
                    "home_team", "away_team", "tournament"
                ).filter(
                    status__in=UPCOMING_STATUSES,
                    start_timestamp__gt=(
                        batch_as_of
                        + timedelta(hours=min_hours_ahead)
                    ),
                    start_timestamp__lte=(
                        batch_as_of
                        + timedelta(hours=hours_ahead)
                    ),
                ).order_by("start_timestamp", "pk")
            )
            invocation_mode = "batch"

        candidates = len(matches)
        if options["benchmark"]:
            self._benchmark(matches, batch_as_of, options, started)
            return

        existing_ids = set(
            MagicscorePredictionSnapshot.objects.filter(
                match_id__in=[match.pk for match in matches],
                model_version=MODEL_VERSION,
                snapshot_label=snapshot_label,
            ).values_list("match_id", flat=True)
        )
        for match in matches:
            if match.pk in existing_ids:
                self.stdout.write(f"SKIP_EXISTING match={match.pk}")
        pending = [match for match in matches if match.pk not in existing_ids]
        if not pending:
            self._summary(
                candidates=candidates,
                existing=len(existing_ids),
                predicted=0,
                insufficient=0,
                failed=0,
                elapsed=time.perf_counter() - started,
                prediction_seconds=0.0,
            )
            return

        try:
            predictor = MagicscoreV091Predictor(options["artifact_dir"])
            artifact_fit_cutoff = parse_datetime(predictor.manifest["fit_cutoff"])
            if artifact_fit_cutoff is None or timezone.is_naive(artifact_fit_cutoff):
                raise ValueError("Artifact fit_cutoff must be timezone-aware")
            manifest_path = predictor.artifact_dir / "manifest.json"
            manifest_sha256 = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
            context_started = time.perf_counter()
            context = predictor.prepare_batch(batch_as_of)
            self.stdout.write(
                "BATCH_CONTEXT "
                f"as_of={batch_as_of.isoformat()} "
                f"history={context.feature_state.processed_matches} "
                f"seconds={time.perf_counter() - context_started:.3f}"
            )
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        predicted = 0
        insufficient = 0
        failed = 0
        prediction_seconds = 0.0
        for match in pending:
            lookup = {
                "match": match,
                "model_version": MODEL_VERSION,
                "snapshot_label": snapshot_label,
            }
            prediction_started = time.perf_counter()
            try:
                result = context.predict(match)
            except ValueError as exc:
                prediction_seconds += time.perf_counter() - prediction_started
                insufficient += 1
                self.stdout.write(
                    self.style.WARNING(f"SKIP match={match.pk} reason={exc}")
                )
                continue
            except Exception as exc:  # Keep one bad target from losing the batch summary.
                prediction_seconds += time.perf_counter() - prediction_started
                failed += 1
                self.stderr.write(
                    self.style.ERROR(
                        f"FAILED match={match.pk} error={type(exc).__name__}: {exc}"
                    )
                )
                continue
            prediction_seconds += time.perf_counter() - prediction_started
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
                "generated_at": batch_as_of,
                "data_cutoff": batch_as_of,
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
                    existing_ids.add(match.pk)
                    self.stdout.write(f"SKIP_EXISTING match={match.pk}")
                    continue
                raise
            predicted += 1
            self.stdout.write(
                self.style.SUCCESS(f"RECORDED match={match.pk} snapshot={snapshot.pk}")
            )

        self._summary(
            candidates=candidates,
            existing=len(existing_ids),
            predicted=predicted,
            insufficient=insufficient,
            failed=failed,
            elapsed=time.perf_counter() - started,
            prediction_seconds=prediction_seconds,
        )

    def _benchmark(self, matches, batch_as_of, options, started):
        limit = options["benchmark_limit"]
        if limit < 10:
            raise CommandError("--benchmark-limit must be at least 10")
        if len(matches) < 10:
            raise CommandError("Benchmark requires at least 10 upcoming matches")
        try:
            predictor = MagicscoreV091Predictor(options["artifact_dir"])
        except (FileNotFoundError, KeyError, OSError, TypeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        batch_started = time.perf_counter()
        context = predictor.prepare_batch(batch_as_of)
        selected = [
            match for match in matches
            if context.feature_state.ready(match.home_team_id, match.away_team_id)
        ][:limit]
        if len(selected) < 10:
            raise CommandError("Benchmark requires at least 10 matches with sufficient history")
        optimized = [context.predict(match) for match in selected]
        optimized_seconds = time.perf_counter() - batch_started
        legacy_started = time.perf_counter()
        legacy = [predictor.predict(match, batch_as_of) for match in selected]
        legacy_seconds = time.perf_counter() - legacy_started
        probability_paths = (
            (None, "p_home"), (None, "p_draw"), (None, "p_away"),
            ("attack_defense", "p_home"), ("attack_defense", "p_draw"),
            ("attack_defense", "p_away"), ("sos_poisson", "p_home"),
            ("sos_poisson", "p_draw"), ("sos_poisson", "p_away"),
            ("direct", "p_home"), ("direct", "p_draw"), ("direct", "p_away"),
        )
        max_delta = 0.0
        for old, new in zip(legacy, optimized):
            for component, key in probability_paths:
                old_value = old[key] if component is None else old[component][key]
                new_value = new[key] if component is None else new[component][key]
                max_delta = max(max_delta, abs(old_value - new_value))
        self.stdout.write(
            "BENCHMARK "
            f"matches={len(selected)} as_of={batch_as_of.isoformat()} "
            f"old_seconds={legacy_seconds:.3f} new_seconds={optimized_seconds:.3f} "
            f"speedup={legacy_seconds / optimized_seconds:.2f}x "
            f"max_probability_delta={max_delta:.3e} "
            f"total_seconds={time.perf_counter() - started:.3f} read_only=true"
        )

    def _summary(
        self, *, candidates, existing, predicted, insufficient, failed,
        elapsed, prediction_seconds,
    ):
        average = prediction_seconds / predicted if predicted else 0.0
        self.stdout.write(
            "BATCH_SUMMARY "
            f"candidates={candidates} existing_skipped={existing} "
            f"predicted={predicted} insufficient_history_skipped={insufficient} "
            f"failed={failed} elapsed_seconds={elapsed:.3f} "
            f"average_prediction_seconds={average:.6f}"
        )
