from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.models import ApiFootballOddsSnapshot

from data_collector.beton_altenar.api_context import (
    ApiContextStatus,
    load_snapshot_api_context,
    fixtures_from_api_context,
)
from data_collector.beton_altenar.longitudinal import discover_snapshots
from data_collector.beton_altenar.parser import BetonAltenarParser
from data_collector.beton_altenar.target_coverage import market_usability
from data_collector.management.commands.audit_beton_primary_v1 import _events


DEFAULT_JOIN = Path(
    "artifacts/odds_beton_identity_v1_2/universe_join/"
    "exact_time_universe_join_2026-09-30_2026-10-01.json"
)

DEFAULT_HISTORY = Path("cache/beton_altenar/history")


class Command(BaseCommand):
    help = (
        "Shadow coverage audit: BETON best-fuzzy >= threshold + "
        "reverse/orientation check, compared with API-Football only"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--join-artifact",
            default=str(DEFAULT_JOIN),
        )
        parser.add_argument(
            "--history-root",
            default=str(DEFAULT_HISTORY),
        )
        parser.add_argument(
            "--threshold",
            type=float,
            default=55.0,
        )
        parser.add_argument(
            "--orientation-margin",
            type=float,
            default=8.0,
        )
        parser.add_argument(
            "--candidate-margin",
            type=float,
            default=8.0,
        )
        parser.add_argument(
            "--output",
            default=(
                "artifacts/odds_beton_identity_v1_2/"
                "identity_55_coverage.json"
            ),
        )

    @staticmethod
    def _pct(n, d):
        return 100.0 * n / d if d else 0.0

    @staticmethod
    def _find_snapshot(history_root, local_date, event_count):
        snapshots = discover_snapshots(history_root)

        candidates = [
            s for s in snapshots
            if s.local_date.isoformat() == local_date
        ]

        candidates = sorted(
            candidates,
            key=lambda s: s.captured_at,
            reverse=True,
        )

        for snapshot in candidates:
            events = _events(snapshot)
            if len(events) == event_count:
                return snapshot, events

        raise CommandError(
            f"No immutable BETON snapshot found for "
            f"{local_date} with exactly {event_count} events"
        )

    @staticmethod
    def _best_rows(case):
        rows = case.get("rows") or []
        result = []

        for row in rows:
            best = row.get("best") or {}
            second = row.get("second") or {}

            try:
                score = float(best.get("pair_score"))
                direct = float(best.get("direct_score"))
                reverse = float(best.get("reverse_score"))
            except (TypeError, ValueError):
                continue

            try:
                second_score = float(second.get("pair_score"))
            except (TypeError, ValueError):
                second_score = None

            orientation_margin = abs(direct - reverse)

            candidate_margin = (
                score - second_score
                if second_score is not None
                else None
            )

            result.append(
                {
                    "beton_event_id": str(row["beton_event_id"]),
                    "api_fixture_id": str(best["api_fixture_id"]),
                    "score": score,
                    "direct_score": direct,
                    "reverse_score": reverse,
                    "orientation": best.get("orientation"),
                    "orientation_margin": orientation_margin,
                    "candidate_margin": candidate_margin,
                    "home": row.get("beton_home"),
                    "away": row.get("beton_away"),
                    "api_home": best.get("api_home"),
                    "api_away": best.get("api_away"),
                }
            )

        return result

    @staticmethod
    def _apply_policy(rows, threshold, orientation_margin, candidate_margin):
        """
        Policy requested for shadow:

        1. Take the best fuzzy candidate.
        2. Best score >= threshold.
        3. DIRECT vs REVERSE must be separated by >= orientation_margin.
        4. Best candidate must beat the second candidate by >= candidate_margin.
        5. One API fixture can belong to only one BETON event.
        """
        eligible = []

        for row in rows:
            if row["score"] < threshold:
                continue

            if row["orientation_margin"] < orientation_margin:
                continue

            if (
                row["candidate_margin"] is not None
                and row["candidate_margin"] < candidate_margin
            ):
                continue

            eligible.append(row)

        # One-to-one collision resolution:
        # highest fuzzy score keeps the API fixture.
        by_fixture = defaultdict(list)

        for row in eligible:
            by_fixture[row["api_fixture_id"]].append(row)

        accepted = []

        for fixture_id, candidates in by_fixture.items():
            candidates.sort(
                key=lambda x: (
                    -x["score"],
                    -x["orientation_margin"],
                    -(
                        x["candidate_margin"]
                        if x["candidate_margin"] is not None
                        else -1
                    ),
                    x["beton_event_id"],
                )
            )
            accepted.append(candidates[0])

        accepted.sort(
            key=lambda x: (
                -x["score"],
                x["beton_event_id"],
            )
        )

        return eligible, accepted

    @staticmethod
    def _beton_market_flags(events):
        """
        Build provider-market availability directly from the immutable
        BETON snapshot.

        Any usable market = at least one active/valid market.
        CORE = complete 1X2 + OU2.5 + BTTS.
        """
        result = {}

        for event in events:
            u = market_usability(event)

            result[str(event.source_event_id)] = {
                "any_usable": u.active_odds > 0,
                "usable_1x2": u.usable_1x2,
                "usable_ou25": u.usable_ou25,
                "usable_btts": u.usable_btts,
                "usable_core": u.usable_core_markets,
                "active_odds": u.active_odds,
            }

        return result

    @staticmethod
    def _api_available_fixture_ids(fixture_ids):
        """
        API-Football-only T24 availability over the exact frozen API universe.
        """
        rows = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                available=True,
                fixture_id__in=list(fixture_ids),
            )
            .values("fixture_id")
            .distinct()
        )

        return {
            str(row["fixture_id"])
            for row in rows
        }

    def handle(self, *args, **options):
        join_path = Path(options["join_artifact"])
        history_root = Path(options["history_root"])
        output_path = Path(options["output"])

        threshold = float(options["threshold"])
        orientation_margin = float(options["orientation_margin"])
        candidate_margin = float(options["candidate_margin"])

        if not join_path.exists():
            raise CommandError(f"Missing join artifact: {join_path}")

        payload = json.loads(
            join_path.read_text(encoding="utf-8")
        )

        cases = payload.get("cases")
        if not isinstance(cases, list):
            raise CommandError("Join artifact has no `cases` list")

        report = {
            "schema_version": "beton_identity_55_coverage_v1",
            "mode": "SHADOW_ONLY",
            "no_database_writes": True,
            "no_production_changes": True,
            "policy": {
                "best_fuzzy_threshold": threshold,
                "orientation_margin": orientation_margin,
                "candidate_margin": candidate_margin,
                "one_to_one": True,
            },
            "cases": [],
        }

        for case in cases:
            target_date = str(case["date"])
            beton_count = int(case["beton_events"])
            api_count = int(case["api_fixtures"])

            snapshot, events = self._find_snapshot(
                history_root,
                target_date,
                beton_count,
            )

            context = load_snapshot_api_context(snapshot)

            if context.status != ApiContextStatus.AVAILABLE_VALID:
                raise CommandError(
                    f"{target_date}: invalid API context: "
                    f"{context.status}"
                )

            fixtures = fixtures_from_api_context(context)

            if len(fixtures) != api_count:
                raise CommandError(
                    f"{target_date}: artifact API count={api_count}, "
                    f"context API count={len(fixtures)}"
                )

            api_fixture_ids = {
                str(f.api_football_fixture_id)
                for f in fixtures
            }

            all_rows = self._best_rows(case)

            eligible, accepted = self._apply_policy(
                all_rows,
                threshold,
                orientation_margin,
                candidate_margin,
            )

            accepted = [
                row
                for row in accepted
                if row["api_fixture_id"] in api_fixture_ids
            ]

            accepted_by_event = {
                row["beton_event_id"]: row
                for row in accepted
            }

            market_flags = self._beton_market_flags(events)

            beton_any_fixture_ids = set()
            beton_1x2_fixture_ids = set()
            beton_ou25_fixture_ids = set()
            beton_btts_fixture_ids = set()
            beton_core_fixture_ids = set()

            for row in accepted:
                flags = market_flags.get(
                    row["beton_event_id"],
                    {},
                )

                fixture_id = row["api_fixture_id"]

                if flags.get("any_usable"):
                    beton_any_fixture_ids.add(fixture_id)

                if flags.get("usable_1x2"):
                    beton_1x2_fixture_ids.add(fixture_id)

                if flags.get("usable_ou25"):
                    beton_ou25_fixture_ids.add(fixture_id)

                if flags.get("usable_btts"):
                    beton_btts_fixture_ids.add(fixture_id)

                if flags.get("usable_core"):
                    beton_core_fixture_ids.add(fixture_id)

            api_any = self._api_available_fixture_ids(
                api_fixture_ids
            )

            union_any = api_any | beton_any_fixture_ids
            union_1x2 = beton_1x2_fixture_ids
            union_ou25 = beton_ou25_fixture_ids
            union_btts = beton_btts_fixture_ids

            # We only add BETON here; API market-family decomposition is
            # deliberately not inferred from raw bookmaker JSON.
            # The primary requested comparison is ANY usable odds coverage.
            recovered_any = beton_any_fixture_ids - api_any

            case_report = {
                "date": target_date,
                "beton_events": beton_count,
                "api_fixtures": api_count,
                "snapshot": {
                    "captured_at": snapshot.captured_at.isoformat(),
                    "event_count": len(events),
                    "api_context": str(context.path),
                },
                "identity": {
                    "all_best_candidates": len(all_rows),
                    "score_ge_threshold": sum(
                        r["score"] >= threshold
                        for r in all_rows
                    ),
                    "orientation_pass": sum(
                        r["orientation_margin"] >= orientation_margin
                        for r in all_rows
                        if r["score"] >= threshold
                    ),
                    "candidate_margin_pass": sum(
                        (
                            r["candidate_margin"] is None
                            or r["candidate_margin"] >= candidate_margin
                        )
                        for r in all_rows
                        if (
                            r["score"] >= threshold
                            and r["orientation_margin"] >= orientation_margin
                        )
                    ),
                    "eligible_before_collision": len(eligible),
                    "accepted_after_one_to_one": len(accepted),
                    "coverage_pct": round(
                        self._pct(len(accepted), api_count),
                        3,
                    ),
                    "orientation_counts": {
                        "DIRECT": sum(
                            r["orientation"] == "DIRECT"
                            for r in accepted
                        ),
                        "SWAPPED": sum(
                            r["orientation"] == "SWAPPED"
                            for r in accepted
                        ),
                    },
                },
                "odds_coverage": {
                    "api_only_any": len(api_any),
                    "api_only_any_pct": round(
                        self._pct(len(api_any), api_count),
                        3,
                    ),
                    "beton_55_any": len(beton_any_fixture_ids),
                    "beton_55_any_pct": round(
                        self._pct(
                            len(beton_any_fixture_ids),
                            api_count,
                        ),
                        3,
                    ),
                    "api_plus_beton_55_any": len(union_any),
                    "api_plus_beton_55_any_pct": round(
                        self._pct(len(union_any), api_count),
                        3,
                    ),
                    "incremental_beton_any": len(recovered_any),
                    "incremental_pp": round(
                        self._pct(len(union_any), api_count)
                        - self._pct(len(api_any), api_count),
                        3,
                    ),
                    "incremental_relative_pct": round(
                        (
                            100.0 * len(recovered_any) / len(api_any)
                            if api_any
                            else 0.0
                        ),
                        3,
                    ),
                    "beton_55_1x2": len(beton_1x2_fixture_ids),
                    "beton_55_ou25": len(beton_ou25_fixture_ids),
                    "beton_55_btts": len(beton_btts_fixture_ids),
                    "beton_55_core3": len(beton_core_fixture_ids),
                },
                "accepted": accepted,
            }

            report["cases"].append(case_report)

            self.stdout.write("")
            self.stdout.write("=" * 100)
            self.stdout.write(
                f"DATE {target_date} — FUZZY {threshold:.1f}"
            )
            self.stdout.write("=" * 100)

            self.stdout.write(
                f"API fixtures:                  {api_count}"
            )
            self.stdout.write(
                f"BETON events:                  {beton_count}"
            )
            self.stdout.write(
                f"BEST >= {threshold:.1f}:                 "
                f"{case_report['identity']['score_ge_threshold']}"
            )
            self.stdout.write(
                f"ORIENTATION >= {orientation_margin:.1f}:     "
                f"{case_report['identity']['orientation_pass']}"
            )
            self.stdout.write(
                f"ELIGIBLE before collision:      "
                f"{len(eligible)}"
            )
            self.stdout.write(
                f"ACCEPTED one-to-one:            "
                f"{len(accepted)} "
                f"({case_report['identity']['coverage_pct']:.3f}%)"
            )

            self.stdout.write("")
            self.stdout.write(
                f"API-only odds:                  "
                f"{len(api_any)}/{api_count} "
                f"({case_report['odds_coverage']['api_only_any_pct']:.3f}%)"
            )
            self.stdout.write(
                f"BETON via fuzzy {threshold:.1f}:          "
                f"{len(beton_any_fixture_ids)}/{api_count} "
                f"({case_report['odds_coverage']['beton_55_any_pct']:.3f}%)"
            )
            self.stdout.write(
                f"API + BETON {threshold:.1f}:             "
                f"{len(union_any)}/{api_count} "
                f"({case_report['odds_coverage']['api_plus_beton_55_any_pct']:.3f}%)"
            )
            self.stdout.write(
                f"NEW fixtures from BETON:         "
                f"+{len(recovered_any)}"
            )
            self.stdout.write(
                f"Coverage gain:                  "
                f"+{case_report['odds_coverage']['incremental_pp']:.3f} pp"
            )
            self.stdout.write(
                f"Relative gain:                  "
                f"+{case_report['odds_coverage']['incremental_relative_pct']:.3f}%"
            )

            self.stdout.write("")
            self.stdout.write(
                f"BETON 1X2:                       "
                f"{len(beton_1x2_fixture_ids)}"
            )
            self.stdout.write(
                f"BETON OU2.5:                     "
                f"{len(beton_ou25_fixture_ids)}"
            )
            self.stdout.write(
                f"BETON BTTS:                      "
                f"{len(beton_btts_fixture_ids)}"
            )
            self.stdout.write(
                f"BETON CORE_3:                    "
                f"{len(beton_core_fixture_ids)}"
            )

        output_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        output_path.write_text(
            json.dumps(
                report,
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        self.stdout.write("")
        self.stdout.write("=" * 100)
        self.stdout.write("MULTI-DAY TOTAL")
        self.stdout.write("=" * 100)

        total_api = sum(
            int(case["api_fixtures"])
            for case in report["cases"]
        )

        # Reconstruct weighted totals from accepted fixture sets.
        total_api_any = 0
        total_union = 0

        for case in report["cases"]:
            total_api_any += int(
                case["odds_coverage"]["api_only_any"]
            )
            total_union += int(
                case["odds_coverage"]["api_plus_beton_55_any"]
            )

        self.stdout.write(
            f"API-only:                       "
            f"{total_api_any}/{total_api} "
            f"({self._pct(total_api_any, total_api):.3f}%)"
        )
        self.stdout.write(
            f"API + BETON fuzzy {threshold:.1f}:       "
            f"{total_union}/{total_api} "
            f"({self._pct(total_union, total_api):.3f}%)"
        )
        self.stdout.write(
            f"Incremental fixtures:            "
            f"+{total_union - total_api_any}"
        )
        self.stdout.write(
            f"Incremental coverage:            "
            f"+{self._pct(total_union, total_api) - self._pct(total_api_any, total_api):.3f} pp"
        )

        self.stdout.write("")
        self.stdout.write(f"REPORT: {output_path}")
        self.stdout.write("NO DATABASE WRITES")
        self.stdout.write("NO PRODUCTION CHANGES")
