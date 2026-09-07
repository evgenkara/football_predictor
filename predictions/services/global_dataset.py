"""Global API-Football dataset V1. Legacy research stays in dataset.py."""
import csv
import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from time import monotonic

from django.conf import settings
from django.db.models import F, OuterRef, Q, Subquery

from football.models import ExternalMatchId, ExternalProvider, Match, MatchStatistics
from football.services.point_in_time import ENRICHMENTS, FEATURE_COLUMNS, STATS, PointInTimeState

SCHEMA_VERSION = "global_api_football_v1"
PROVIDER = ExternalProvider.API_FOOTBALL
METADATA_COLUMNS = (
    "match_id", "api_football_fixture_id", "start_timestamp", "tournament_id",
    "tournament_name", "season_id", "season_name", "home_team_id", "away_team_id",
    "home_team", "away_team",
)
TARGET_COLUMNS = (
    "target_home_goals", "target_away_goals", "target_total_goals",
    "target_goal_difference", "target_result", "target_home_win", "target_draw",
    "target_away_win", "target_btts", "target_over_1_5", "target_over_2_5",
    "target_over_3_5", "target_home_over_0_5", "target_home_over_1_5",
    "target_away_over_0_5", "target_away_over_1_5",
)
COLUMNS = (*METADATA_COLUMNS, *FEATURE_COLUMNS, *TARGET_COLUMNS)
MATCH_FIELDS = (
    "id", "api_football_fixture_id", "start_timestamp", "tournament_id",
    "tournament__name", "season_id", "season__name", "home_team_id",
    "away_team_id", "home_team__name", "away_team__name", "home_score", "away_score",
)
STAT_FIELDS = tuple(f"{side}_{name}" for side in ("home", "away") for name in ENRICHMENTS)


def targets(home, away):
    total = home + away
    result = "H" if home > away else "A" if home < away else "D"
    return dict(zip(TARGET_COLUMNS, (
        home, away, total, home - away, result, int(result == "H"),
        int(result == "D"), int(result == "A"), int(home > 0 and away > 0),
        int(total > 1.5), int(total > 2.5), int(total > 3.5),
        int(home > 0.5), int(home > 1.5), int(away > 0.5), int(away > 1.5),
    )))


class GlobalDatasetBuilder:
    def __init__(self, *, date_from=None, date_to=None, tournament_id=None,
                 season_id=None, limit=None, all_matches=False, batch_size=500,
                 progress=None, progress_every=10000):
        if not ((date_from and date_to) or limit is not None or all_matches):
            raise ValueError("Require both --from/--to, --limit, or explicit --all")
        if date_from and date_to and date_from > date_to:
            raise ValueError("--from must be on or before --to")
        if limit is not None and limit <= 0:
            raise ValueError("--limit must be positive")
        if not 1 <= batch_size <= 5000 or progress_every <= 0:
            raise ValueError("Batch size must be 1..5000; progress interval must be positive")
        if any(value is not None and value <= 0 for value in (tournament_id, season_id)):
            raise ValueError("Canonical tournament/season IDs must be positive")
        self.date_from, self.date_to = date_from, date_to
        self.lower = datetime.combine(date_from, time.min, timezone.utc) if date_from else None
        self.upper = (datetime.combine(date_to + timedelta(days=1), time.min, timezone.utc)
                      if date_to else None)
        self.tournament_id, self.season_id = tournament_id, season_id
        self.limit, self.batch_size = limit, batch_size
        self.progress, self.progress_every = progress, progress_every
        self.state = None
        self.report = {}

    def _queryset(self):
        # Scalar subquery avoids multiplying canonical targets with fixture aliases.
        mapping = ExternalMatchId.objects.filter(
            match_id=OuterRef("pk"), provider=PROVIDER,
        ).order_by("pk").values("external_id")[:1]
        qs = Match.objects.filter(
            status="finished", home_score__isnull=False, away_score__isnull=False,
            home_team__isnull=False, away_team__isnull=False,
            tournament__isnull=False, season__isnull=False,
            season__tournament_id=F("tournament_id"),
            home_score__gte=0, away_score__gte=0,
        ).exclude(home_team_id=F("away_team_id")).annotate(
            api_football_fixture_id=Subquery(mapping),
        )
        if self.upper:
            qs = qs.filter(start_timestamp__lt=self.upper)
        return qs

    def _batches(self):
        # Keyset pages bound client memory even with server-side cursors disabled.
        # No OFFSET, raw JSON, per-target history queries or full-table row list.
        qs = self._queryset()
        cursor = None
        while True:
            page = qs
            if cursor:
                timestamp, match_id = cursor
                page = page.filter(start_timestamp__gte=timestamp).filter(
                    Q(start_timestamp__gt=timestamp)
                    | Q(start_timestamp=timestamp, pk__gt=match_id)
                )
            batch = list(page.order_by("start_timestamp", "pk").values(*MATCH_FIELDS)[:self.batch_size])
            if not batch:
                return
            stats = {row["match_id"]: row for row in MatchStatistics.objects.filter(
                provider=PROVIDER, match_id__in=[m["id"] for m in batch],
            ).values("match_id", *STAT_FIELDS)}
            yield batch, stats
            cursor = (batch[-1]["start_timestamp"], batch[-1]["id"])
            if len(batch) < self.batch_size:
                return

    def _is_target(self, match):
        return (match["api_football_fixture_id"] is not None
                and (self.lower is None or match["start_timestamp"] >= self.lower)
                and (self.tournament_id is None or match["tournament_id"] == self.tournament_id)
                and (self.season_id is None or match["season_id"] == self.season_id))

    def iter_rows(self):
        self.state = PointInTimeState()
        self.report = {
            "schema_version": SCHEMA_VERSION, "provider": str(PROVIDER),
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "date_range": {"from": str(self.date_from) if self.date_from else None,
                           "to": str(self.date_to) if self.date_to else None},
            "tournament_id": self.tournament_id, "season_id": self.season_id,
            "history_universe": "canonical CORE across providers and competitions",
            "statistics_provider": str(PROVIDER),
            "cold_start_definition": "either team has fewer than 5 prior matches",
            "consistency": "Keyset batches; source must remain stable for repeatable exports",
            "limit": self.limit, "targets_scanned": 0, "matches_processed": 0,
            "row_count": 0, "cold_start_rows": 0, "rows_with_stats_history": 0,
            "rows_with_xg_history": 0, "feature_count": len(FEATURE_COLUMNS),
            "columns": len(COLUMNS), "first_kickoff": None, "last_kickoff": None,
            "metadata_columns": METADATA_COLUMNS, "feature_columns": FEATURE_COLUMNS,
            "target_columns": TARGET_COLUMNS,
        }
        for batch, stats in self._batches():
            for match in batch:
                kickoff = match["start_timestamp"]
                self.state.begin(kickoff, match["id"])
                self.report["matches_processed"] += 1
                home, away = match["home_team_id"], match["away_team_id"]
                if self._is_target(match):
                    self.report["targets_scanned"] += 1
                    features = self.state.features(home, away, kickoff)
                    row = dict(zip(METADATA_COLUMNS, (
                        match["id"], match["api_football_fixture_id"], kickoff.isoformat(),
                        match["tournament_id"], match["tournament__name"],
                        match["season_id"], match["season__name"], home, away,
                        match["home_team__name"], match["away_team__name"],
                    )))
                    row.update(features)
                    row.update(targets(match["home_score"], match["away_score"]))
                    self.report["row_count"] += 1
                    self.report["cold_start_rows"] += int(
                        min(features["home_prior_matches"], features["away_prior_matches"]) < 5)
                    for kind, names in (("stats", STATS), ("xg", ("xg",))):
                        self.report[f"rows_with_{kind}_history"] += int(any(
                            features[f"{side}_{scope}_last_20_{name}_count"] > 0
                            for side in ("home", "away") for scope in ("overall", "venue")
                            for name in names))
                    self.report["first_kickoff"] = self.report["first_kickoff"] or kickoff.isoformat()
                    self.report["last_kickoff"] = kickoff.isoformat()
                    yield row
                    if self.limit and self.report["row_count"] >= self.limit:
                        return
                # Scores and full-time stats enter pending state only AFTER emission.
                self.state.stage_result(home, away, match["home_score"], match["away_score"],
                                        stats.get(match["id"], {}))
                if self.progress and self.report["matches_processed"] % self.progress_every == 0:
                    self.progress(self.report.copy())

    def export_csv(self, output_path):
        root = (Path(settings.BASE_DIR) / "datasets").resolve()
        path = Path(output_path)
        if not path.is_absolute():
            path = Path(settings.BASE_DIR) / path
        path = path.resolve()
        if not path.is_relative_to(root) or path == root or path.suffix.lower() != ".csv":
            raise ValueError("Output must be a .csv file inside datasets/")
        report_path = path.with_suffix(".report.json")
        if path.exists() or report_path.exists():
            raise ValueError("Output or report already exists; choose a new filename")
        path.parent.mkdir(parents=True, exist_ok=True)
        started = monotonic()
        # Exclusive creation preserves existing operational artifacts.
        with path.open("x", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            for row in self.iter_rows():
                writer.writerow(row)
        self.report.update(elapsed_seconds=round(monotonic() - started, 3),
                           output=str(path), report_output=str(report_path), complete=True)
        with report_path.open("x", encoding="utf-8") as stream:
            json.dump(self.report, stream, indent=2)
            stream.write("\n")
        return self.report
