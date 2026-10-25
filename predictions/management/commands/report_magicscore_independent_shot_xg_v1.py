"""Offline read-only independent aggregate-shot xG proxy experiment.

Read Match and API-Football normalized MatchStatistics on collector. Train on
earlier fixtures only; require exact unchanged stats/version available as-of.
No provider requests, database mutations, or production model promotion.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone as django_timezone

from football.models import Match, MatchStatistics
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.model_arena.independent_shot_xg_v1 import (
    FIELDS, make_predictions, valid_event, observed_before,
)

DEFAULT_SINCE = "2023-01-01"
MAX_ROWS = 80000


def parse_date(text):
    return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)


def choose_cutoffs(matches):
    days = sorted({m["kickoff"].date() for m in matches})
    if len(days) < 30:
        raise CommandError(f"Insufficient completed matchdays: {len(days)}")
    train = days[int(len(days)*.60)]
    test = days[int(len(days)*.80)]
    if train >= test:
        raise CommandError("non-increasing train/test split")
    return (datetime.combine(train, datetime.min.time(), tzinfo=timezone.utc),
            datetime.combine(test, datetime.min.time(), tzinfo=timezone.utc))


class Command(BaseCommand):
    help = "Read-only own-shot-xG model vs lagged-goals and T24 market, RPS/LL/Brier"

    def add_arguments(self, parser):
        parser.add_argument("--since", default=DEFAULT_SINCE)
        parser.add_argument("--until", default=None)

    def handle(self, *args, **options):
        start = parse_date(options["since"])
        end = parse_date(options["until"]) if options["until"] else django_timezone.now()
        if start >= end:
            raise CommandError("--since must be before --until")

        matches = list(
            Match.objects.filter(
                start_timestamp__gte=start, start_timestamp__lt=end,
                status="finished", home_score__isnull=False,
                away_score__isnull=False)
            .order_by("start_timestamp", "id")
            .values("id", "start_timestamp", "updated_at", "home_team_id",
                    "away_team_id", "tournament_id", "home_score", "away_score")
            [:MAX_ROWS]
        )
        base = [{
            "id": int(r["id"]), "kickoff": r["start_timestamp"],
            "result_updated_at": r["updated_at"], "home_id": r["home_team_id"],
            "away_id": r["away_team_id"], "tournament_id": r["tournament_id"],
            "home_goals": r["home_score"], "away_goals": r["away_score"],
        } for r in matches]
        if len(matches) < 300:
            raise CommandError(f"Too few finished fixtures: {len(matches)}")
        train, test = choose_cutoffs(base)
        ids = [m["id"] for m in base]
        by_id = {m["id"]: m for m in base}
        stats = []
        counts = Counter()
        fields = ("match_id", "updated_at") + FIELDS
        for r in (MatchStatistics.objects.filter(
                provider="api_football", match_id__in=ids)
                .values(*fields).order_by("match_id").iterator(chunk_size=2000)):
            mid = int(r["match_id"])
            m = by_id.get(mid)
            if not m:
                continue
            e = {**m, "updated_at": r["updated_at"]}
            e.update({k: r[k] for k in FIELDS})
            if not valid_event(e):
                counts["incomplete_or_inconsistent_shots"] += 1
                continue
            stats.append(e)
        odds_by_id = {}
        test_ids = [m["id"] for m in base if m["kickoff"] >= train]
        # T24 quotes are immutable reference snapshots with pre-kickoff
        # capture. Use provider-side actual observation time as feature asof.
        from predictions.services.model_arena.prospective_v2 import market_from_snapshot
        for snap in (ApiFootballOddsSnapshot.objects.filter(
                match_id__in=test_ids, snapshot_label="T24",
                available=True, bookmaker_count__gte=2)
                .select_related("match").iterator(chunk_size=250)):
            if not (snap.captured_at and snap.source_updated_at
                    and snap.source_updated_at <= snap.captured_at
                    and train <= snap.captured_at < snap.kickoff):
                counts["invalid_t24_time"] += 1
                continue
            try:
                market = market_from_snapshot(snap)
            except (ValueError, TypeError, KeyError):
                market = None
            if market is None:
                counts["invalid_t24_odds"] += 1
                continue
            probs = {side: float(market["market_p"][idx])
                     for idx, side in enumerate(("H", "D", "A"))}
            if any(p <= 0 or p >= 1 for p in probs.values()):
                continue
            odds_by_id[int(snap.match_id)] = {
                "captured_at": snap.captured_at, "probability": probs}
        report = make_predictions(base, stats, train_cutoff=train,
                                  test_cutoff=test, odds_by_match=odds_by_id)
        self.stdout.write("MAGICSCORE INDEPENDENT SHOT xG* — CHRONOLOGICAL HOLDOUT")
        self.stdout.write("xG* means independently fitted aggregate-shot scoring proxy, NOT event-level shot xG.")
        self.stdout.write(f"Completed fixtures={len(base)} normalized_complete_stats={len(stats)} "
                          f"T24_1X2={len(odds_by_id)} exclusions={dict(counts)}")
        self.stdout.write(f"Training boundary={train.isoformat()} Test boundary={test.isoformat()}")
        self.stdout.write("Stats eligibility: kickoff+72h, stats.updated_at and match.updated_at "
                          "must all be <= prediction asof.")
        if "error" in report:
            self.stdout.write(f"RESEARCH NOT SCORED: {report}")
            self.stdout.write("NO FALLBACK TO LEAKY ARCHIVAL STATS.")
            return
        self.stdout.write(f"FITTED_SHOT_PROXY_STATES={report['fit_n']} "
                          f"VALIDATION={report['validation']} HOLDOUT={report['test']} "
                          f"SHRINK_WEIGHT={report['weight_from_validation']}")
        self.stdout.write("Metrics lower is better. RPS=ordered goal-difference H-D-A, "
                          "1X2 LL/Brier; OU25/BTTS logloss only for shot-based models.")
        for model in ("goals", "shot", "selected", "market", "selected_matched"):
            row = report[model]
            self.stdout.write(f"{model.upper()} N={row['n']} "
                              + " ".join(f"{k}={v:.5f}" for k, v in row.items()
                                         if k != "n"))
        for reference, delta in report["paired_holdout_deltas"].items():
            self.stdout.write(f"PAIRED_RPS_SELECTED_MINUS_{reference.upper()} "
                              f"N={delta['n']} DAYS={delta['days']} "
                              f"MEAN_DELTA={delta.get('mean_rps_delta', 'N/A')} "
                              f"CI95_DAY={delta.get('ci95_day', 'N/A')}")
        self.stdout.write("PROMOTION_ALLOWED=NO. Historical holdout is NOT prospective proof.")
        self.stdout.write("RESEARCH ONLY; no provider HTTP, no DB writes, "
                          "no Telegram, no automatic model promotion or betting tickets.")
