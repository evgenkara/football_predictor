"""End-to-end no-HTTP provider-agnostic stats and lineup delivery."""
from datetime import timedelta
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from provider_data.models import (
    Provider, ProviderMatchLink, ProviderRawSnapshot,
    ProviderMatchStatisticsObservation, ProviderMatchLineupObservation,
    ProviderLineupPlayerObservation,
)
from provider_data.services.multisource_match_center import (
    project_multisource_details,
)
from predictions.services.product_sync import build_live_delta_payload, build_product_payload
from web.services.match_center import build_match_center, build_match_live_state


class MultiProviderDeliveryTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        tournament = Tournament.objects.create(name="Verified stats league")
        season = Season.objects.create(tournament=tournament, name="2026")
        home = Team.objects.create(name="East United")
        away = Team.objects.create(name="West City")
        self.match = Match.objects.create(
            home_team=home, away_team=away,
            tournament=tournament, season=season,
            status="live", home_score=1, away_score=0,
            start_timestamp=self.now - timedelta(minutes=25),
        )
        self.provider = Provider.objects.create(
            name="GOAL", slug="goal_api", is_enabled=True,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="native-777",
            source_kickoff=self.match.start_timestamp,
            is_safe=True, is_verified=True,
        )
        self.stats_snapshot = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="team_match_stats",
            external_match_id="native-777", semantic_status="success",
            fetched_at=self.now - timedelta(minutes=2),
            payload={"original": "preserved"},
        )
        self.obs = ProviderMatchStatisticsObservation.objects.create(
            snapshot=self.stats_snapshot, provider=self.provider,
            match=self.match, external_match_id="native-777",
            normalization_version="goal_stats_v1",
            stats={
                "home_shots": 9, "away_shots": 4,
                "home_possession": 60, "away_possession": 40,
                "home_corners": 5, "away_corners": 1,
            }, available_pair_count=3,
        )
        self.lineup_snapshot = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups",
            external_match_id="native-777", semantic_status="success",
            fetched_at=self.now - timedelta(minutes=2),
            payload={"original": "lineups-preserved"},
        )
        self.lineup = ProviderMatchLineupObservation.objects.create(
            snapshot=self.lineup_snapshot, provider=self.provider,
            match=self.match, external_match_id="native-777",
            normalization_version="goal_lineups_v1",
            home_formation="4-4-2", away_formation="4-3-3",
            home_starter_count=8, away_starter_count=8,
        )
        for side in ("home", "away"):
            for i in range(8):
                ProviderLineupPlayerObservation.objects.create(
                    lineup=self.lineup, provider=self.provider,
                    match=self.match, external_match_id="native-777",
                    side=side, row_index=i, starter=True,
                    external_player_id=f"{side}-{i}",
                    player_name=f"{side.title()} Player {i}",
                    shirt_number=str(i+1), lineup_position="M",
                )

    def _project(self, apply=False):
        return project_multisource_details(now=self.now, apply=apply)

    def test_preview_is_read_only_and_apply_exposes_stats_and_lineup(self):
        preview = self._project()
        self.assertEqual(preview["goal_api.statistics.eligible"], 1)
        self.assertEqual(preview["goal_api.lineups.eligible"], 1)
        self.assertEqual(RawMatchData.objects.filter(provider="goal_api").count(), 0)
        report = self._project(apply=True)
        self.assertEqual(report["goal_api.statistics.updated"], 1)
        self.assertEqual(report["goal_api.lineups.updated"], 1)
        self.assertEqual(RawMatchData.objects.filter(provider="goal_api").count(), 2)
        live = build_match_live_state(self.match)
        self.assertEqual(live["statistics_source"], "goal_api")
        self.assertEqual({s["key"]: s for s in live["statistics"]}["Total Shots"]["home"], 9)
        full = build_match_center(self.match)
        self.assertEqual(full["statistics_source"], "goal_api")
        self.assertEqual(full["lineup_source"], "goal_api")
        self.assertEqual(len(full["home_lineup"]["start"]), 8)
        self.assertEqual(full["home_lineup"]["pitch_players"], [])
        self.assertEqual(self._project(apply=True)["goal_api.statistics.unchanged"], 1)

    def test_targeted_projection_does_not_touch_unselected_match(self):
        from django.core.management import call_command
        from unittest.mock import patch

        # Fully normalized and strictly verified GOAL observations are
        # already stored. Only the requested canonical match may be changed.
        another = Match.objects.create(
            home_team=self.match.home_team,
            away_team=self.match.away_team,
            tournament=self.match.tournament, season=self.match.season,
            status="live", start_timestamp=self.match.start_timestamp,
        )
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command(
                "rescue_live_multisource_details",
                "--match-ids", str(another.pk),
                "--apply",
            )
        self.assertEqual(RawMatchData.objects.count(), 0)
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("No provider HTTP")):
            call_command(
                "rescue_live_multisource_details",
                "--match-ids", str(self.match.pk),
                "--apply",
            )
        self.assertEqual(RawMatchData.objects.count(), 2)
        self.assertEqual(
            RawMatchData.objects.filter(match=self.match).count(), 2,
        )

    def test_existing_api_football_stats_always_win(self):
        self._project(apply=True)
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "East United"}, "statistics": [
                    {"type": "Total Shots", "value": 99}]},
                {"team": {"name": "West City"}, "statistics": [
                    {"type": "Total Shots", "value": 1}]},
            ]},
        )
        full = build_match_center(self.match)
        self.assertNotEqual(full["statistics_source"], "goal_api")
        self.assertEqual({s["key"]: s for s in full["statistics"]}["Total Shots"]["home"], 99)
        self.assertEqual(
            full["statistics_field_sources"]["Total Shots"]["home"],
            "api_football",
        )
        self.assertEqual(full["statistics_source"], "raw")

    def test_verified_identity_is_required(self):
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        self._project(apply=True)
        self.assertFalse(RawMatchData.objects.filter(provider="goal_api").exists())

    def test_snapshot_identity_mismatch_is_rejected(self):
        self.stats_snapshot.external_match_id = "wrong"
        self.stats_snapshot.save(update_fields=["external_match_id"])
        report = self._project(apply=True)
        self.assertEqual(report["goal_api.statistics.blocked"], 1)
        self.assertFalse(RawMatchData.objects.filter(provider="goal_api", data_type="statistics").exists())

    def test_stale_live_snapshots_are_not_used(self):
        for snap in (self.stats_snapshot, self.lineup_snapshot):
            snap.fetched_at = self.now - timedelta(minutes=35)
            snap.save(update_fields=["fetched_at"])
        report = self._project(apply=True)
        self.assertEqual(report["goal_api.statistics.blocked"], 1)
        self.assertEqual(report["goal_api.lineups.blocked"], 1)

    def test_statistic_conflicts_are_not_guessed(self):
        self.obs.conflicts = {"home_shots": [9, 11]}
        self.obs.stats = {
            "home_shots": 9, "away_shots": 4,
            "home_possession": 60, "away_possession": 40,
        }
        self.obs.save(update_fields=["stats", "conflicts"])
        report = self._project(apply=True)
        self.assertEqual(report["goal_api.statistics.empty"], 1)

    def test_schema_five_live_delta_and_full_export_include_verified_raw(self):
        self._project(apply=True)
        delta = build_live_delta_payload(
            since=self.now - timedelta(minutes=10), now=timezone.now(),
        )
        sent = delta["sections"]["football.RawMatchData"]["rows"]
        self.assertEqual(
            {r["data_type"] for r in sent if r["provider"] == "goal_api"},
            {"statistics", "lineups"},
        )
        self.assertEqual(delta["schema_version"], 5)
        full = build_product_payload(now=timezone.now())
        self.assertEqual(
            {r["data_type"] for r in full["sections"]["football.RawMatchData"]["rows"]
             if r["provider"] == "goal_api"},
            {"statistics", "lineups"},
        )

    def test_another_provider_same_pipeline_without_new_adapter(self):
        self.provider.slug = "jleague_official"
        self.provider.save(update_fields=["slug"])
        self._project(apply=True)
        self.assertEqual(
            RawMatchData.objects.filter(provider="jleague_official").count(), 2
        )
        self.assertEqual(
            build_match_live_state(self.match)["statistics_source"],
            "jleague_official",
        )

    def test_normalized_and_api_stat_names_do_not_duplicate(self):
        from web.services.verified_multisource_fallback import (
            merge_statistics_fields,
        )
        rows, evidence, used, count = merge_statistics_fields(
            [{"key": "home_shots", "home": "3", "away": "—",
              "label": "Удары", "home_share": None, "away_share": None}],
            [("goal_api", [
                {"key": "Total Shots", "home": "99", "away": "5",
                 "label": "Shots", "home_share": 95, "away_share": 5},
            ])],
            original_provider="normalized",
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["key"], "home_shots")
        self.assertEqual(rows[0]["home"], "3")
        self.assertEqual(rows[0]["away"], "5")
        self.assertEqual(evidence["home_shots"],
                         {"home": "normalized", "away": "goal_api"})
        self.assertEqual(count, 1)

    def test_three_way_merge_has_no_overwrite_or_double_count(self):
        from web.services.verified_multisource_fallback import (
            merge_statistics_fields,
        )
        base = [{"key": "Total Shots", "label": "Shots",
                 "home": 0, "away": "—", "home_share": None,
                 "away_share": None}]
        providers = [
            ("promiedos", [
                {"key": "Total Shots", "home": 8, "away": 4},
                {"key": "Corner Kicks", "home": 2, "away": 1},
            ]),
            ("bsd_football", [
                {"key": "Total Shots", "home": 11, "away": 7},
                {"key": "Corner Kicks", "home": 5, "away": 3},
                {"key": "Fouls", "home": 9, "away": 6},
            ]),
        ]
        original = [dict(x) for x in base]
        rows, evidence, used, added = merge_statistics_fields(base, providers)
        output = {row["key"]: row for row in rows}
        self.assertEqual(base, original)
        self.assertEqual(output["Total Shots"]["home"], 0)
        self.assertEqual(output["Total Shots"]["away"], 4)
        self.assertEqual(output["Corner Kicks"]["home"], 2)
        self.assertEqual(output["Fouls"]["home"], 9)
        self.assertEqual(
            evidence["Total Shots"],
            {"home": "api_football", "away": "promiedos"},
        )
        self.assertEqual(used, {"promiedos", "bsd_football"})
        self.assertEqual(added, 5)

    def test_per_field_merge_preserves_api_and_adds_goal_missing_fields(self):
        self._project(apply=True)
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "East United"}, "statistics": [
                    {"type": "Total Shots", "value": 99},
                    {"type": "Corner Kicks", "value": 0}]},
                {"team": {"name": "West City"}, "statistics": [
                    {"type": "Total Shots", "value": 1},
                    {"type": "Corner Kicks", "value": 0}]},
            ]},
        )
        live = build_match_live_state(self.match)
        stats = {x["key"]: x for x in live["statistics"]}
        self.assertEqual(stats["Total Shots"]["home"], 99)
        self.assertEqual(stats["Total Shots"]["away"], 1)
        self.assertEqual(stats["Corner Kicks"]["home"], 0)
        self.assertEqual(stats["Ball Possession"]["home"], "60%")
        self.assertEqual(stats["Ball Possession"]["away"], "40%")
        self.assertEqual(live["statistics_source"], "api_football")
        self.assertEqual(
            live["statistics_field_sources"]["Total Shots"]["home"],
            "api_football",
        )
        self.assertEqual(
            live["statistics_field_sources"]["Corner Kicks"]["home"],
            "api_football",
        )
        self.assertEqual(
            live["statistics_field_sources"]["Ball Possession"]["home"],
            "goal_api",
        )
        self.assertEqual(live["statistics_sources"], ["api_football", "goal_api"])

    def test_partial_api_metric_fills_only_missing_away_side(self):
        self._project(apply=True)
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "East United"}, "statistics": [
                    {"type": "Total Shots", "value": 0}]},
                {"team": {"name": "West City"}, "statistics": []},
            ]},
        )
        live = build_match_live_state(self.match)
        shots = {x["key"]: x for x in live["statistics"]}["Total Shots"]
        self.assertEqual(shots["home"], 0)
        self.assertEqual(shots["away"], 4)
        self.assertEqual(
            live["statistics_field_sources"]["Total Shots"],
            {"home": "api_football", "away": "goal_api"},
        )

    def test_promiedos_bridge_can_fill_missing_verified_metric(self):
        self._project(apply=True)
        RawMatchData.objects.create(
            match=self.match, provider="promiedos", data_type="statistics",
            data={"response": [
                {"team": {"name": "East United"}, "statistics": [
                    {"type": "Fouls", "value": "7"}]},
                {"team": {"name": "West City"}, "statistics": [
                    {"type": "Fouls", "value": "9"}]},
            ], "_source": {
                "normalizer": "promiedos_statistics_bridge_v1",
                "provider": "promiedos",
                "snapshot_id": 101,
                "external_match_id": "native-pro-44",
                "snapshot_fetched_at": self.now.isoformat(),
            }},
        )
        live = build_match_live_state(self.match)
        fouls = {x["key"]: x for x in live["statistics"]}["Fouls"]
        self.assertEqual(fouls["home"], "7")
        self.assertEqual(fouls["away"], "9")
        self.assertEqual(live["statistics_field_sources"]["Fouls"]["home"], "promiedos")
        self.assertEqual(live["statistics_sources"], ["goal_api", "promiedos"])

    def test_stale_live_fallback_still_blocked_with_partial_api(self):
        self._project(apply=True)
        stale = RawMatchData.objects.get(
            match=self.match, provider="goal_api", data_type="statistics"
        )
        stale.data["_source"]["snapshot_fetched_at"] = (
            self.now - timedelta(minutes=45)
        ).isoformat()
        stale.save(update_fields=["data"])
        RawMatchData.objects.create(
            match=self.match, provider="api_football", data_type="statistics",
            data={"response": [
                {"team": {"name": "East United"}, "statistics": [
                    {"type": "Total Shots", "value": 2}]},
                {"team": {"name": "West City"}, "statistics": [
                    {"type": "Total Shots", "value": 3}]},
            ]},
        )
        live = build_match_live_state(self.match)
        self.assertNotIn(
            "Ball Possession", {x["key"] for x in live["statistics"]}
        )

    def _finished_historical(self, *, days_ago=2):
        kickoff = self.now - timedelta(days=days_ago)
        self.match.status = "finished"
        self.match.start_timestamp = kickoff
        self.match.save(update_fields=["status", "start_timestamp"])
        self.link.source_kickoff = kickoff
        self.link.save(update_fields=["source_kickoff"])
        for snap in (self.stats_snapshot, self.lineup_snapshot):
            snap.fetched_at = kickoff + timedelta(hours=3)
            snap.save(update_fields=["fetched_at"])

    def _assert_finished_replay_reaches_product(self, provider_slug):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command

        self._finished_historical()
        self.assertFalse(project_multisource_details(
            now=self.now, apply=True,
        ))
        self.assertFalse(RawMatchData.objects.filter(match=self.match).exists())

        preview = project_multisource_details(
            now=self.now, historical_days=3,
        )
        self.assertEqual(preview[provider_slug + ".statistics.eligible"], 1)
        self.assertEqual(preview[provider_slug + ".lineups.eligible"], 1)
        self.assertFalse(RawMatchData.objects.filter(match=self.match).exists())

        # Existing normalized saved RAW only. No new provider/network calls.
        with patch("requests.sessions.Session.request",
                   side_effect=AssertionError("M1 attempted HTTP")):
            stdout = StringIO()
            call_command(
                "project_verified_multisource_details",
                apply=True, historical_days=3, stdout=stdout,
            )
        self.assertIn("HTTP=0", stdout.getvalue())
        self.assertEqual(RawMatchData.objects.filter(
            match=self.match, provider=provider_slug,
        ).count(), 2)

        center = build_match_center(self.match)
        self.assertEqual(
            {row["key"]: row for row in center["statistics"]}["Total Shots"]["home"],
            9,
        )
        self.assertEqual(center["statistics_field_sources"]["Total Shots"]["home"],
                         provider_slug)
        self.assertEqual(center["lineup_source"], provider_slug)

        full = build_product_payload(now=self.now)
        shipped = [
            row for row in full["sections"]["football.RawMatchData"]["rows"]
            if row["provider"] == provider_slug
        ]
        self.assertEqual({row["data_type"] for row in shipped},
                         {"statistics", "lineups"})
        self.assertTrue(all(row["match_id"] == self.match.pk for row in shipped))
        self.assertEqual(
            {row["data"]["_source"]["snapshot_id"] for row in shipped},
            {self.stats_snapshot.pk, self.lineup_snapshot.pk},
        )

        # Missing-first idempotence: already-shipped history does not block
        # the next missing fixture or generate duplicate product facts.
        again = project_multisource_details(
            now=self.now, apply=True, historical_days=3,
        )
        self.assertNotIn(provider_slug + ".statistics.updated", again)
        self.assertEqual(RawMatchData.objects.filter(match=self.match).count(), 2)

    def test_m1_finished_goal_raw_to_match_center_and_product(self):
        self._assert_finished_replay_reaches_product("goal_api")

    def test_m1_finished_bsd_raw_to_match_center_and_product(self):
        self.provider.slug = "bsd_football"
        self.provider.save(update_fields=["slug"])
        self._assert_finished_replay_reaches_product("bsd_football")

    def test_m1_historical_rejects_unverified_prekickoff_and_live(self):
        self._finished_historical()
        self.link.is_verified = False
        self.link.save(update_fields=["is_verified"])
        blocked = project_multisource_details(
            now=self.now, historical_days=3, apply=True,
        )
        self.assertFalse(blocked)  # SQL excludes unverified history before cap.
        self.assertFalse(RawMatchData.objects.filter(match=self.match).exists())

        self.link.is_verified = True
        self.link.save(update_fields=["is_verified"])
        for snap in (self.stats_snapshot, self.lineup_snapshot):
            snap.fetched_at = self.match.start_timestamp - timedelta(hours=1)
            snap.save(update_fields=["fetched_at"])
        self.assertFalse(project_multisource_details(
            now=self.now, historical_days=3, apply=True,
        ))
        self.assertFalse(RawMatchData.objects.filter(match=self.match).exists())

        for snap in (self.stats_snapshot, self.lineup_snapshot):
            snap.fetched_at = self.match.start_timestamp + timedelta(hours=3)
            snap.save(update_fields=["fetched_at"])
        self.match.status = "live"
        self.match.save(update_fields=["status"])
        self.assertFalse(project_multisource_details(
            now=self.now, historical_days=3, apply=True,
        ))
        self.assertFalse(RawMatchData.objects.filter(match=self.match).exists())

    def test_m1_replay_prefers_latest_snapshot_before_work_cap(self):
        self._finished_historical()
        newer = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="team_match_stats",
            external_match_id="native-777", semantic_status="success",
            fetched_at=self.stats_snapshot.fetched_at + timedelta(minutes=15),
            payload={"preserved": "newer"},
        )
        ProviderMatchStatisticsObservation.objects.create(
            snapshot=newer, provider=self.provider,
            match=self.match, external_match_id="native-777",
            normalization_version="goal_stats_v1",
            stats={
                "home_shots": 12, "away_shots": 4,
                "home_possession": 60, "away_possession": 40,
            }, available_pair_count=2,
        )
        # Only one historical candidate is permitted per capability.
        report = project_multisource_details(
            now=self.now, apply=True, historical_days=3, limit=2,
        )
        self.assertEqual(report["goal_api.statistics.updated"], 1)
        row = RawMatchData.objects.get(
            match=self.match, provider="goal_api", data_type="statistics",
        )
        self.assertEqual(row.data["_source"]["snapshot_id"], newer.pk)
        self.assertEqual(row.data["response"][0]["statistics"][0]["value"], 12)

    def test_m1_preserves_prior_provider_raw_when_replaying_history(self):
        self._finished_historical()
        previous = {"response": [{"team": {"name": "East United"},
                                   "statistics": [{"type": "Total Shots", "value": 99}]}]}
        prior = RawMatchData.objects.create(
            match=self.match, provider="goal_api",
            data_type="statistics", data=previous,
        )
        projected = project_multisource_details(
            now=self.now, historical_days=3, apply=True,
        )
        self.assertNotIn("goal_api.statistics.updated", projected)
        prior.refresh_from_db()
        self.assertEqual(prior.data, previous)
        # Another missing capability from that provider is still recoverable.
        self.assertEqual(projected["goal_api.lineups.updated"], 1)

    def test_m1_historical_sync_excludes_unverified_and_unbounded_raw(self):
        self._finished_historical()
        RawMatchData.objects.create(
            match=self.match, provider="unsupported_provider",
            data_type="statistics",
            data={"response": [{"team": {"name": "East United"}}]},
        )
        old = build_product_payload(now=self.now)
        self.assertFalse([
            row for row in old["sections"]["football.RawMatchData"]["rows"]
            if row["provider"] == "unsupported_provider"
        ])
        with self.assertRaisesMessage(ValueError, "historical_days"):
            project_multisource_details(now=self.now, historical_days=4)

    def test_no_events_are_invented(self):
        self._project(apply=True)
        self.assertFalse(
            RawMatchData.objects.filter(provider="goal_api", data_type="event").exists()
        )
