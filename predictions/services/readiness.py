"""ML-001: aggregate-only archive audit; never builds features or changes data."""
from datetime import timezone
from time import monotonic

from django.db import DatabaseError, connection, transaction
from django.db.models import (
    Case, CharField, Count, Exists, F, FilteredRelation, Max, Min,
    OuterRef, Q, Value, When,
)
from django.db.models.functions import ExtractYear

from football.models import (
    ExternalMatchId, ExternalProvider, ExternalSeasonId, ExternalTournamentId,
    Match, MatchStatistics, RawMatchData,
)

PROVIDER = ExternalProvider.API_FOOTBALL
FIELDS = (
    "xg", "shots", "shots_on_goal", "shots_off_goal", "blocked_shots",
    "shots_inside_box", "shots_outside_box", "possession", "corners",
    "offsides", "fouls", "yellow_cards", "red_cards", "goalkeeper_saves",
    "goals_prevented", "passes", "passes_accurate", "passes_pct",
)
SCORED = Q(status="finished", home_score__isnull=False, away_score__isnull=False)
CORE = (
    SCORED & Q(home_team__isnull=False, away_team__isnull=False,
               tournament__isnull=False, season__isnull=False, start_timestamp__isnull=False)
    & ~Q(home_team_id=F("away_team_id"))
    & Q(season__tournament_id=F("tournament_id"))
    & Q(home_score__gte=0, away_score__gte=0)
)


def percentage(count, total):
    return round(100 * count / total, 2) if total else None


def metric(count, total):
    return {"count": count, "percentage": percentage(count, total)}


def compatibility_report():
    """Versioned, reviewed static findings, NOT a dynamic proof of safety."""
    findings = [
        ("canonical_lookup", "BLOCKER", "predictions/services/dataset.py:DatasetBuilder.build/_build_row/_build_elo_tracker",
         "Tournament/season lookup and season metadata use sofascore_id; API-Football-only canonical entities cannot be selected by their canonical/external IDs."),
        ("statistics_reader", "BLOCKER", "football/services/features.py:TeamFeatureBuilder._get_matches/_get_match_statistics",
         "Reads RawMatchData SofaScore statistics/ALL/groups/statisticsItems, not MatchStatistics. API-Football response blocks yield missing features; no normalized provider selection exists."),
        ("provider_mixing", "BLOCKER", "football/services/features.py:TeamFeatureBuilder._get_match_statistics",
         "Prefetch omits provider and uses the first raw row without ordering; fallback get can raise MultipleObjectsReturned. Mixed-provider selection is silent in the prefetched path."),
        ("prior_features", "PASS", "football/services/features.py:TeamFeatureBuilder._get_matches; football/services/match_features.py:MatchFeatureBuilder._build_team",
         "Form/goals/statistics/derived windows use finished matches with start_timestamp strictly less than target kickoff. Target score is not passed into team features."),
        ("target_labels", "PASS", "predictions/services/dataset.py:DatasetBuilder._build_row/build",
         "Target scores are exported as target_* labels after historical features; Elo features are read before the target update in finally, including skipped rows."),
        ("elo_ties", "WARNING", "football/services/elo.py:EloTracker.update; predictions/services/dataset.py:DatasetBuilder.build",
         "EloTracker has no clock guard. Sequential updates can expose an equal-kickoff result to a later tied row sharing a team. Initial history is strictly earlier; subsequent updates cover only selected targets, not all intervening fixtures."),
        ("poisson", "PASS", "football/services/poisson.py:PoissonPredictor.predict/_league_history",
         "League and team goal histories use finished scored matches strictly before target kickoff; target outcome is not an input."),
        ("poisson_identity", "BLOCKER", "football/services/poisson.py:PoissonPredictor._league_history",
         "League lookup still uses tournament__sofascore_id; history is materialized per prediction and is unsuitable for a blind million-row run."),
        ("availability_time", "WARNING", "football/models.py:Match/RawMatchData/MatchStatistics; football/services/features.py:TeamFeatureBuilder._get_matches",
         "Kickoff ordering is not proof a prior match had finished or its stats were available at target time. Current corrected/backfilled data are read without historical availability/version cutoff."),
        ("history_quality", "WARNING", "football/services/features.py:TeamFeatureBuilder._get_matches",
         "Team history spans providers and tournaments, excludes names containing friendly, but does not require both scores. CORE audit history estimates intentionally use scored matches."),
        ("evaluation", "WARNING", "predictions/management/commands/evaluate_baseline_1x2.py; evaluate_out_of_time_1x2.py; evaluate_markets.py",
         "Baseline uses chronological row folds and explicit feature columns; equal timestamps can straddle folds. Out-of-time sorts caller-supplied files but does not enforce disjoint IDs or train max < test min. Market command retains SofaScore lookups."),
    ]
    return {
        "review": "ML-001 static code review; re-review after pipeline changes",
        "dataset_builder": "NOT_READY", "provider_neutrality": "BLOCKER",
        "temporal_leakage": "WARNING",
        "findings": [dict(id=i, status=s, source=p, detail=d) for i, s, p, d in findings],
        "blockers": [d for _, s, _, d in findings if s == "BLOCKER"],
        "canonical_aliases": {
            "expected_goals": "xg", "total_shots": "shots",
            "shots_on_target": "shots_on_goal", "accurate_passes": "passes_accurate",
            "pass_accuracy": "passes_accurate / passes (passes_pct has percentage units)",
        },
        "unsupported_sofascore_features": [
            "big_chances", "big_chances_scored", "big_chances_missed", "touches_penalty_area",
            "final_third_entries", "through_balls", "recoveries", "interceptions",
            "total_tackles", "clearances", "big_chance_conversion",
        ],
        "coverage_degradation": "API-Football-only raw statistics are not parsed by current features; even normalized xG/shots/possession/corners/pass features remain unavailable to that reader.",
        "recommended_next_step": "Review production CORE/STATS/XG, chronology, competition coverage and anomalies; explicitly scope ML-002 canonical/provider-neutral point-in-time dataset adaptation using existing builders.",
    }


class AuditFailure(Exception):
    """Only safe metadata and completed results cross the service boundary."""
    def __init__(self, report):
        self.report = report
        super().__init__("Readiness section failed")


def safe_failure(exc):
    cause = exc.__cause__
    code = getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
    code = code or getattr(exc, "sqlstate", None) or getattr(exc, "pgcode", None)
    # SQLSTATE is exactly five ASCII uppercase letters/digits, never free text.
    if not isinstance(code, str) or len(code) != 5 or any(c not in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ" for c in code):
        code = None
    classification = {"57014": "timeout", "55P03": "lock_timeout"}.get(code, "database_error")
    if isinstance(exc, TimeoutError):
        classification = "total_budget"
    return {"classification": classification, "sqlstate": code,
            "exception_class": ("TimeoutError" if isinstance(exc, TimeoutError) else
                                next((cls.__name__ for cls in type(exc).__mro__
                                      if cls.__module__ == "django.db.utils"), "DatabaseError"))}


class TrainingReadinessAudit:
    """Bounded reports, short read-only transactions, no raw payload selection.

    PostgreSQL: 15s per statement, 1s lock wait; 120s total query budget.
    Each section has its own snapshot, so concurrent ingestion may cause drift.
    """
    def __init__(self, *, by_competition=False, history_sample=0, top=20, field_coverage=False, details=False, progress=None):
        if not 0 <= history_sample <= 200:
            raise ValueError("history_sample must be between 0 and 200")
        if not 1 <= top <= 100:
            raise ValueError("top must be between 1 and 100")
        self.field_coverage = field_coverage
        self.details = details
        self.progress = progress or (lambda *args: None)
        self.summary_result = None
        self.by_competition = by_competition
        self.history_sample = history_sample
        self.top = top
        self.universe = Match.objects.order_by().filter(Exists(
            ExternalMatchId.objects.filter(provider=PROVIDER, match_id=OuterRef("pk"))
        ))
        self.scored = self.universe.filter(SCORED)
        linked_ids = ExternalMatchId.objects.order_by().filter(provider=PROVIDER).values("match_id")
        self.raw = RawMatchData.objects.order_by().filter(provider=PROVIDER, match_id__in=linked_ids)
        self.stats = MatchStatistics.objects.order_by().filter(provider=PROVIDER, match_id__in=linked_ids)

    def query_names(self, section):
        return {
            "summary": ["status_counts", "universe_and_anomalies"],
            "tiers": ["core_stats_xg"],
            "raw": ["raw_type_counts", "normalization_status_and_attempts", "safe_error_signatures"],
            "yearly": ["yearly_coverage"],
            "competitions": ["top_tournaments"] + (["competition_seasons"] if self.by_competition else [])
                            + ["tournament_mappings", "season_mappings"],
            "normalized": ["all_field_pairs", "provider_rows", "linked_rows"],
            "details": ["scored_details", "distinct_teams", "mapping_rows", "mapping_multiplicity"],
            "history": ["sample_targets", "prior_history_thresholds"],
        }.get(section, [])

    def run(self):
        # Nested PostgreSQL transactions would retain SET LOCAL and locks until
        # the caller commits. Require ownership of each short transaction.
        if connection.vendor == "postgresql" and (connection.in_atomic_block or not connection.get_autocommit()):
            raise ValueError("Audit requires an autocommit connection")
        self.summary_result = None
        started = monotonic()
        report = {"audit": "ML-001A", "provider": str(PROVIDER), "read_only": True,
                  "status": "ok", "sections": {},
                  "consistency": "Per-section snapshots; concurrent backfill can cause small cross-section differences.",
                  "limits": {"statement_seconds": 15, "lock_wait_seconds": 1, "total_seconds": 120},
                  "elapsed_seconds": {}}
        sections = [
            ("summary", self.summary, True, True),
            ("tiers", self.tiers, True, True),
            ("raw", self.raw_coverage, True, True),
            ("yearly", self.yearly, True, True),
            ("compatibility", compatibility_report, True, True),
            ("competitions", self.competitions, False, True),
            ("normalized", self.normalized_coverage, False, self.field_coverage),
            ("details", self.archive_details, False, self.details),
            ("history", self.history, False, bool(self.history_sample)),
        ]
        enabled_count = sum(enabled for _, _, _, enabled in sections)
        index = 0
        for name, calculate, essential, enabled in sections:
            metadata = {"status": "disabled", "essential": essential, "elapsed_seconds": 0.0}
            report["sections"][name] = metadata
            if not enabled:
                continue
            index += 1
            self.progress("start", name, {"index": index, "total": enabled_count})
            section_start = monotonic()
            query_number = 0

            def budget(execute, sql, params, many, context):
                nonlocal query_number
                if not sql.lstrip().upper().startswith("SELECT"):
                    return execute(sql, params, many, context)
                query_number += 1
                names = self.query_names(name)
                query_name = names[query_number - 1] if query_number <= len(names) else "aggregate"
                metadata.update(query_number=query_number, query_name=query_name)
                query = {"name": query_name, "status": "ok"}
                metadata.setdefault("queries", []).append(query)
                self.progress("query", name, {"query_number": query_number, "query_name": query_name})
                query_start = monotonic()
                try:
                    if query_start - started > 120:
                        raise TimeoutError()
                    return execute(sql, params, many, context)
                except (DatabaseError, TimeoutError):
                    query["status"] = "failed"
                    raise
                finally:
                    query["elapsed_seconds"] = round(monotonic() - query_start, 3)

            failed = False
            try:
                if name == "compatibility":
                    report[name] = calculate()
                else:
                    with connection.execute_wrapper(budget), transaction.atomic():
                        if connection.vendor == "postgresql":
                            with connection.cursor() as cursor:
                                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                                cursor.execute("SET LOCAL statement_timeout = '15s'")
                                cursor.execute("SET LOCAL lock_timeout = '1s'")
                        report[name] = calculate()
                metadata["status"] = "ok"
                if name == "summary":
                    self.summary_result = report[name]
            except (DatabaseError, TimeoutError) as exc:
                report.pop(name, None)
                metadata.update(safe_failure(exc))
                optional_timeout = not essential and metadata["classification"] in ("timeout", "lock_timeout", "total_budget")
                metadata["status"] = "skipped_timeout" if optional_timeout else "failed"
                report["status"] = "partial" if optional_timeout else "failed"
                failed = not optional_timeout
            metadata["elapsed_seconds"] = round(monotonic() - section_start, 3)
            report["elapsed_seconds"][name] = metadata["elapsed_seconds"]
            self.progress("end", name, metadata)
            report["elapsed_seconds"]["total"] = round(monotonic() - started, 3)
            if failed:
                raise AuditFailure(report) from None
        return report

    def denominator(self, key):
        if self.summary_result is not None:
            return self.summary_result[key]
        return self.scored.count() if key == "finished_scored" else self.universe.count()

    def summary(self):
        result = {}
        statuses = dict(self.universe.values("status").annotate(n=Count("pk")).values_list("status", "n"))
        result["statuses"] = {s: statuses.get(s, 0) for s in (
            "finished", "scheduled", "live", "postponed", "cancelled", "abandoned")}
        result["statuses"]["other"] = sum(n for s, n in statuses.items() if s not in result["statuses"])
        result["other_statuses"] = {s: n for s, n in statuses.items() if s not in result["statuses"]}
        anomalies = {
            "same_teams": Q(home_team_id=F("away_team_id")),
            "missing_home_team": Q(home_team__isnull=True), "missing_away_team": Q(away_team__isnull=True),
            "missing_tournament": Q(tournament__isnull=True), "missing_season": Q(season__isnull=True),
            "null_kickoff": Q(start_timestamp__isnull=True),
            "season_tournament_mismatch": ~Q(season__tournament_id=F("tournament_id")),
            "negative_scores": Q(home_score__lt=0) | Q(away_score__lt=0),
            "large_scores_warning": Q(home_score__gt=20) | Q(away_score__gt=20),
        }
        counts = self.universe.aggregate(
            linked=Count("pk"), finished_scored=Count("pk", filter=SCORED),
            **{k: Count("pk", filter=v) for k, v in anomalies.items()})
        result.update(linked=counts.pop("linked"), finished_scored=counts.pop("finished_scored"))
        result["anomalies"] = counts
        return result

    def archive_details(self):
        result = {}
        result["finished_scored_details"] = self.scored.aggregate(
            earliest=Min("start_timestamp"), latest=Max("start_timestamp"),
            tournaments=Count("tournament_id", distinct=True), seasons=Count("season_id", distinct=True))
        teams = self.scored.values_list("home_team_id", flat=True).union(self.scored.values_list("away_team_id", flat=True))
        result["finished_scored_details"]["teams"] = teams.count()
        links = ExternalMatchId.objects.order_by().filter(provider=PROVIDER)
        result["mappings"] = {
            "rows": links.count(),
            "canonical_matches_with_multiple_api_ids": links.values("match_id").annotate(n=Count("pk")).filter(n__gt=1).count(),
            "duplicate_external_id_groups": 0,
            "schema": "Unique(provider, external_id); duplicate external IDs are prevented by schema. Multiple IDs per canonical match are permitted.",
        }
        return result

    def raw_coverage(self):
        total = self.denominator("linked")
        counts = dict(self.raw.values("data_type").annotate(n=Count("match_id")).values_list("data_type", "n"))
        coverage = {t: {"present": counts.get(t, 0), "missing": total - counts.get(t, 0),
                        "percentage": percentage(counts.get(t, 0), total)}
                    for t in ("fixture", "event", "statistics", "lineups", "players")}
        statistics = self.raw.filter(data_type="statistics")
        status_names = ("pending", "success", "empty", "error")
        counts = statistics.aggregate(
            total=Count("pk"),
            **{s: Count("pk", filter=Q(normalization_status=s)) for s in status_names},
            **{f"attempt_{n}": Count("pk", filter=Q(normalization_attempts=n)) for n in range(3)},
            ge3=Count("pk", filter=Q(normalization_attempts__gte=3)))
        statuses = {s: counts[s] for s in status_names}
        attempts = {str(n): counts[f"attempt_{n}"] for n in range(3)}
        attempts["ge3"] = counts["ge3"]
        # Whitelist signatures in SQL. Never return arbitrary exception text or payloads.
        known = (
            "RuntimeError: API-Football team mapping missing",
            "RuntimeError: Could not map statistics blocks to home/away teams",
        )
        signature = Case(
            *[When(normalization_error=s, then=Value(s)) for s in known],
            *[When(normalization_error__startswith=f"{s}:", then=Value(s)) for s in
              ("ValueError", "TypeError", "KeyError", "AttributeError", "RuntimeError", "IntegrityError")],
            default=Value("Other (message suppressed)"), output_field=CharField())
        errors = list(statistics.filter(normalization_status="error").annotate(signature=signature)
                      .values("signature").annotate(count=Count("pk")).order_by("-count", "signature")[:10])
        return {"denominator": total, "coverage": coverage,
                "normalization": {s: statuses.get(s, 0) for s in ("pending", "success", "empty", "error")},
                "unknown_normalization_status_count": counts["total"] - sum(statuses.values()),
                "attempts": attempts, "error_signatures": errors}

    def normalized_coverage(self):
        scored = self.stats.filter(
            match__status="finished", match__home_score__isnull=False, match__away_score__isnull=False)
        total = self.denominator("finished_scored")
        expressions = {"rows": Count("pk")}
        for field in FIELDS:
            home = Q(**{f"home_{field}__isnull": False})
            away = Q(**{f"away_{field}__isnull": False})
            expressions.update({f"count_home_{field}": Count("pk", filter=home),
                                f"count_away_{field}": Count("pk", filter=away),
                                f"count_both_{field}": Count("pk", filter=home & away)})
        counts = scored.aggregate(**expressions)
        fields = {}
        for field in FIELDS:
            h, a, b = (counts[f"count_{p}_{field}"] for p in ("home", "away", "both"))
            fields[field] = {"home": metric(h, total), "away": metric(a, total),
                             "both": metric(b, total), "partial": metric(h + a - 2*b, total),
                             "missing": metric(total - h - a + b, total)}
        return {"provider_rows_all": MatchStatistics.objects.filter(provider=PROVIDER).count(),
                "linked_rows": self.stats.count(), "finished_scored_rows": metric(counts["rows"], total),
                "denominator_finished_scored": total, "fields": fields,
                "note": "Missing includes matches without a normalized row. Coverage measures row/field presence, not successful source status; tiers require a matching SUCCESS source."}

    def decorated(self, queryset):
        # Both joins are at most one row per match by existing unique constraints.
        return queryset.annotate(
            api_raw=FilteredRelation("raw_data_items", condition=Q(raw_data_items__provider=PROVIDER, raw_data_items__data_type="statistics")),
            api_stats=FilteredRelation("normalized_statistics", condition=Q(normalized_statistics__provider=PROVIDER)),
        )

    def tiers(self):
        valid_stats = Q(api_stats__isnull=False, api_raw__normalization_status="success",
                        api_stats__raw_source_id=F("api_raw__id"))
        counts = self.decorated(self.universe).aggregate(
            CORE=Count("pk", filter=CORE), STATS=Count("pk", filter=CORE & valid_stats),
            XG=Count("pk", filter=CORE & valid_stats & Q(api_stats__home_xg__isnull=False, api_stats__away_xg__isnull=False)))
        total = self.denominator("finished_scored")
        return {"denominator_finished_scored": total, **{k: metric(v, total) for k, v in counts.items()}}

    @staticmethod
    def group_counts():
        return dict(finished_scored=Count("pk"),
                    statistics_success=Count("pk", filter=Q(api_raw__normalization_status="success")),
                    statistics_empty=Count("pk", filter=Q(api_raw__normalization_status="empty")),
                    normalized_stats=Count("api_stats"),
                    xg_both=Count("pk", filter=Q(api_stats__home_xg__isnull=False, api_stats__away_xg__isnull=False)),
                    earliest=Min("start_timestamp"), latest=Max("start_timestamp"))

    @staticmethod
    def group_percentages(rows):
        for row in rows:
            row["stats_percentage"] = percentage(row["normalized_stats"], row["finished_scored"])
            row["xg_percentage"] = percentage(row["xg_both"], row["finished_scored"])
        return rows

    def yearly(self):
        rows = list(self.decorated(self.scored).annotate(year=ExtractYear("start_timestamp", tzinfo=timezone.utc))
                    .values("year").annotate(**self.group_counts()).order_by("year"))
        return self.group_percentages(rows)

    def competitions(self):
        base = self.decorated(self.scored)
        top = list(base.values("tournament_id", "tournament__name").annotate(**self.group_counts())
                   .order_by("-finished_scored", "tournament_id")[:self.top])
        limit = 100 if self.by_competition else 0
        seasons = list(base.values("tournament_id", "tournament__name", "season_id", "season__name")
                       .annotate(**self.group_counts()).order_by("-finished_scored", "tournament_id", "season_id")[:limit + 1]) if self.by_competition else []
        truncated = len(seasons) > limit
        seasons = seasons[:limit]
        tournament_ids = {r["tournament_id"] for r in top + seasons}
        tournament_map = dict(ExternalTournamentId.objects.filter(provider=PROVIDER, tournament_id__in=tournament_ids)
                              .values_list("tournament_id", "external_id"))
        season_map = dict(ExternalSeasonId.objects.filter(provider=PROVIDER, season_id__in=[r["season_id"] for r in seasons])
                         .values_list("season_id", "external_id"))
        for row in top + seasons:
            row["api_football_tournament_id"] = tournament_map.get(row["tournament_id"])
            if "season_id" in row:
                row["api_football_season_id"] = season_map.get(row["season_id"])
        return {"top_tournaments": self.group_percentages(top), "competition_seasons": self.group_percentages(seasons),
                "season_limit": limit, "seasons_truncated": truncated}

    def history(self):
        if not self.history_sample:
            return {"mode": "disabled", "note": "Optional --history-sample 1..200; bounded, biased estimate, not a global percentage."}
        # Latest N targets use kickoff index, no random sort or million-row Python loop.
        ids = list(self.scored.order_by("-start_timestamp", "-pk").values_list("pk", flat=True)[:self.history_sample])
        expressions = {}
        for threshold in (1, 5, 10, 20):
            for side in ("home", "away"):
                prior = Match.objects.order_by().filter(
                    SCORED, Q(home_team_id=OuterRef(f"{side}_team_id")) | Q(away_team_id=OuterRef(f"{side}_team_id")),
                    start_timestamp__lt=OuterRef("start_timestamp"))
                expressions[f"{side}_{threshold}"] = Exists(prior.values("pk")[threshold-1:threshold])
        rows = list(Match.objects.order_by().filter(pk__in=ids).annotate(**expressions).values(*expressions))
        return {"mode": "estimate", "method": "Latest N finished scored API-linked targets (kickoff DESC, pk DESC); recency-biased, not representative of the whole archive. Prior universe: all canonical finished scored matches across providers/competitions, strictly earlier kickoff; no friendly exclusion.",
                "requested": self.history_sample, "sampled": len(rows),
                "both_teams_prior": {str(n): metric(sum(r[f"home_{n}"] and r[f"away_{n}"] for r in rows), len(rows)) for n in (1, 5, 10, 20)}}
