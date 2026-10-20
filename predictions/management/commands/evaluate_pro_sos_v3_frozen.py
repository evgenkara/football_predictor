"""Freeze SOS v3's train-only prior once; evaluate NEW settled matches thereafter.

Run on local collector DB (NOT VPS). HTTP=0, DB writes=0.
The one-time lock file is never silently regenerated or overwritten.
"""
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db.models import F, Q
from django.utils import timezone as dj_timezone

from football.models import Match
from predictions.models import MagicscorePredictionSnapshot
from predictions.services.product_sync import MODEL_VERSION, SNAPSHOT_LABEL
from predictions.services.pro_goal_challengers import evaluate_goal_challengers
from predictions.services.pro_sos_v3_frozen import (
    FORWARD_START, GRID, PRIOR_END_EXCLUSIVE,
    build_lock, evaluate_frozen, lock_digest, validate_lock,
)


class Command(BaseCommand):
    help = ("One-time immutable historical FT prior; subsequent runs evaluate "
            "settled genuine post-freeze prospective forecasts with fixed 0.75. "
            "No HTTP, no DB writes, no publication.")

    def add_arguments(self, parser):
        parser.add_argument("--compare-challengers", action="store_true",
                            help="Also score two predeclared Oct 21–Nov 17 candidates")
        parser.add_argument("--freeze", action="store_true",
                            help="Create the lock file once; fails if it exists")
        parser.add_argument("--lock-file", default=(
            "artifacts/model_arena/pro_sos_v3_frozen.lock.json"
        ))
        parser.add_argument("--through", help="Latest included UTC kickoff day YYYY-MM-DD")
        parser.add_argument("--limit", type=int, default=50000)

    def handle(self, *args, **opts):
        path = Path(opts["lock_file"])
        if not 1 <= opts["limit"] <= 150000:
            raise CommandError("--limit must be 1..150000")
        if opts["freeze"]:
            if path.exists():
                raise CommandError("LOCK_EXISTS: no rewriting or recalibration permitted")
            history = (
                Match.objects.filter(
                    start_timestamp__lt=PRIOR_END_EXCLUSIVE,
                    home_score__gte=0, away_score__gte=0,
                    home_score__lt=GRID, away_score__lt=GRID,
                )
                .filter(Q(status__iexact="FT") | Q(status__iexact="FINISHED"))
                .order_by("-start_timestamp", "-pk")
                .values("id", "start_timestamp", "home_score", "away_score")[:50000]
            )
            try:
                locked = build_lock([
                    {
                        "id": row["id"],
                        "kickoff": row["start_timestamp"],
                        "home_score": row["home_score"],
                        "away_score": row["away_score"],
                    }
                    for row in history
                ])
                validate_lock(locked)
            except (ValueError, TypeError, KeyError) as error:
                raise CommandError(str(error)) from error
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor = None
            try:
                descriptor = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                    descriptor = None
                    output.write(json.dumps(locked, sort_keys=True, indent=2, allow_nan=False))
                    output.write("\n")
                    output.flush()
                    os.fsync(output.fileno())
            except FileExistsError as error:
                raise CommandError("LOCK_EXISTS: refusing refit") from error
            finally:
                if descriptor is not None:
                    os.close(descriptor)
            self.stdout.write(
                "FROZEN SOS V3 LOCK: " + json.dumps({
                    "path": str(path), "sha256": lock_digest(locked),
                    "weight": locked["sos_joint_weight"],
                    "prior_end_exclusive": locked["prior_end_exclusive_utc"],
                    "historical_n": locked["historical_n"],
                }, sort_keys=True))
            self.stdout.write("HTTP=0 DB_WRITES=0 MODEL_PUBLICATION=0")
            return

        if not path.is_file():
            raise CommandError("MISSING_FROZEN_LOCK: run --freeze once; no fallback fit")
        try:
            lock = validate_lock(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, TypeError, KeyError, OSError) as error:
            raise CommandError("INVALID_FROZEN_LOCK: " + str(error)) from error

        now = dj_timezone.now()
        if opts["through"]:
            try:
                day = date.fromisoformat(opts["through"])
            except ValueError as error:
                raise CommandError("--through must be YYYY-MM-DD") from error
            end_exclusive = datetime.combine(
                day + timedelta(days=1), time.min, tzinfo=timezone.utc
            )
            if end_exclusive <= FORWARD_START:
                raise CommandError("through date precedes frozen prospective start")
            end_exclusive = min(now, end_exclusive)
        else:
            end_exclusive = now

        queryset = (
            MagicscorePredictionSnapshot.objects.filter(
                model_version=MODEL_VERSION,
                snapshot_label__iexact=SNAPSHOT_LABEL,
                kickoff__gte=FORWARD_START,
                kickoff__lt=end_exclusive,
                settled=True,
                settlement_status="SETTLED",
                home_score__isnull=False,
                away_score__isnull=False,
                kickoff=F("match__start_timestamp"),
                generated_at__lt=F("kickoff"),
                data_cutoff__lt=F("kickoff"),
                data_cutoff__lte=F("generated_at"),
                artifact_fit_cutoff__lte=F("generated_at"),
            )
            .filter(Q(match__status__iexact="FT")
                    | Q(match__status__iexact="FINISHED"))
            .filter(artifact_fit_cutoff__lte=FORWARD_START)
            .order_by("match_id", "-generated_at", "-pk")
            .values(
                "id", "match_id", "kickoff", "generated_at", "data_cutoff",
                "artifact_fit_cutoff", "p_home", "p_draw", "p_away",
                "sos_lambda_home", "sos_lambda_away",
                "ad_lambda_home", "ad_lambda_away", "home_score",
                "away_score", "match__home_score", "match__away_score",
                "match__tournament_id",
            )[:opts["limit"]]
        )
        rows, seen = [], set()
        for row in queryset:
            # Latest eligible pre-kickoff snapshot per match; never count a
            # fixture several times or choose a snapshot from the outcome.
            if row["match_id"] in seen:
                continue
            seen.add(row["match_id"])
            if (row["home_score"] != row["match__home_score"]
                    or row["away_score"] != row["match__away_score"]):
                continue
            rows.append(row)
        report = evaluate_frozen(rows, lock)
        report["snapshot_model_version"] = MODEL_VERSION
        report["through_utc_exclusive"] = end_exclusive.isoformat()
        self.stdout.write("PRO SOS V3 FIXED 0.75: " + json.dumps(
            report, sort_keys=True, ensure_ascii=False, allow_nan=False,
        ))
        if opts["compare_challengers"]:
            rivals = evaluate_goal_challengers(rows, lock, cutoff=end_exclusive)
            self.stdout.write("PRO GOAL CHALLENGERS: " + json.dumps(
                rivals, sort_keys=True, ensure_ascii=False, allow_nan=False,
            ))
        self.stdout.write("HTTP=0 DB_WRITES=0 ALPHA_SEARCH=0 MODEL_PUBLICATION=0")
