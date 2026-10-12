from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from chronicle.models import ChronicleEntry
from chronicle.services.collector import collect_chronicle_events, record_release
from football.models import Match, Season, Team, Tournament
from predictions.models import (ApiFootballOddsSnapshot, MagicscoreExpressLeg, MagicscoreExpressPick,
                                MagicscorePredictionSnapshot, MagicscoreTelegramSubscriber)
from predictions.services.magicscore_v091.constants import MODEL_VERSION


class ChronicleCollectorTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        tournament = Tournament.objects.create(name="Chronicle league")
        season = Season.objects.create(tournament=tournament, name="Chronicle season")
        home = Team.objects.create(name="Chronicle home")
        away = Team.objects.create(name="Chronicle away")
        cls.match_fields = dict(tournament=tournament, season=season, home_team=home, away_team=away,
                                status="scheduled")

    def make_snapshots(self, count, *, settled=True):
        now = timezone.now()
        matches = Match.objects.bulk_create([
            Match(**self.match_fields, start_timestamp=now + timedelta(days=1, minutes=i))
            for i in range(count)])
        rows = []
        for i, match in enumerate(matches):
            rows.append(MagicscorePredictionSnapshot(
                match=match, model_version=MODEL_VERSION, snapshot_label="PROSPECTIVE",
                kickoff=match.start_timestamp, generated_at=now, data_cutoff=now,
                artifact_fit_cutoff=now - timedelta(days=100),
                p_home=.7, p_draw=.2, p_away=.1, predicted_outcome="H", confidence=.7,
                high_confidence=False, hc_threshold=.745,
                ad_p_home=.7, ad_p_draw=.2, ad_p_away=.1, ad_lambda_home=1.5, ad_lambda_away=1,
                sos_p_home=.7, sos_p_draw=.2, sos_p_away=.1, sos_lambda_home=1.5, sos_lambda_away=1,
                direct_p_home=.7, direct_p_draw=.2, direct_p_away=.1,
                settlement_status="SETTLED" if settled else "PENDING", settled=settled,
                correct=i % 2 == 0 if settled else None,
                settled_at=now - timedelta(minutes=count - i) if settled else None))
        return MagicscorePredictionSnapshot.objects.bulk_create(rows)

    def test_prediction_first_second_future_and_crossing(self):
        self.make_snapshots(100)
        first = collect_chronicle_events()
        self.assertEqual(first["prediction"].created, ["prediction_settled_100"])
        self.assertNotIn("prediction_settled_250", first["prediction"].created)
        entry = ChronicleEntry.objects.get(event_key="prediction_settled_100")
        self.assertEqual(entry.visibility, ChronicleEntry.Visibility.PUBLIC)
        self.assertEqual(entry.facts["actual_settled_at_collection"], 100)
        self.assertEqual(entry.metrics["wins"], 50)
        self.assertEqual(entry.metrics["accuracy"], 50.0)
        self.assertEqual(entry.metrics["scope"], "current_prospective_snapshot")
        second = collect_chronicle_events()
        self.assertEqual(second["prediction"].created, [])
        self.assertEqual(second["prediction"].already_exists, ["prediction_settled_100"])
        self.make_snapshots(150)
        third = collect_chronicle_events()
        self.assertEqual(third["prediction"].created, ["prediction_settled_250"])
        self.assertEqual(ChronicleEntry.objects.filter(category="PREDICTIONS").count(), 2)

    def test_dry_run_zero_writes(self):
        self.make_snapshots(100)
        output = StringIO()
        call_command("collect_magicscore_chronicle", "--dry-run", stdout=output)
        self.assertEqual(ChronicleEntry.objects.count(), 0)
        self.assertIn("prediction_settled_100", output.getvalue())
        self.assertIn("would_create: 1", output.getvalue())

    def test_express_version_key_and_metrics(self):
        snapshots = self.make_snapshots(50)
        now = timezone.now()
        picks = MagicscoreExpressPick.objects.bulk_create([
            MagicscoreExpressPick(selection_version="express_1x2_shadow_060_v1",
                fingerprint=f"chronicle-{i}", leg_count=2, combined_odds=2.0,
                combined_model_probability=.5, combined_expected_value=0, selected_at=now)
            for i in range(25)])
        odds = ApiFootballOddsSnapshot.objects.bulk_create([
            ApiFootballOddsSnapshot(match=snapshot.match, fixture_id=str(snapshot.match_id),
                kickoff=snapshot.kickoff, captured_at=now, hours_to_kickoff=24)
            for snapshot in snapshots])
        MagicscoreExpressLeg.objects.bulk_create([
            MagicscoreExpressLeg(express_pick=pick, position=position,
                selection_version=pick.selection_version, match=snapshot.match,
                prediction_snapshot=snapshot, odds_snapshot=odds[2 * i + position - 1],
                selected_outcome="H", model_probability=.7, bookmaker_odds=1.5,
                market_fair_probability=.6, edge=.1, expected_value=.05, bookmaker_count=1)
            for i, pick in enumerate(picks)
            for position, snapshot in enumerate(snapshots[2 * i:2 * i + 2], 1)])
        result = collect_chronicle_events()
        self.assertEqual(result["express"].created, ["express_msx060_settled_25"])
        entry = ChronicleEntry.objects.get(event_key="express_msx060_settled_25")
        self.assertEqual(entry.visibility, ChronicleEntry.Visibility.PUBLIC)
        self.assertEqual(entry.facts["experiment"], "MSX060")
        self.assertEqual(entry.facts["current_settled"], 25)
        self.assertEqual(entry.metrics["roi"], -100.0)
        self.assertEqual(entry.facts["wins"], 0)
        self.assertEqual(entry.metrics["average_odds"], 2.0)

    def test_telegram_customers_exclude_admin_and_legacy_admin(self):
        MagicscoreTelegramSubscriber.objects.create(pk=2, telegram_user_id=2, chat_id=2)
        MagicscoreTelegramSubscriber.objects.create(telegram_user_id=3, chat_id=3, is_admin=True)
        MagicscoreTelegramSubscriber.objects.bulk_create([
            MagicscoreTelegramSubscriber(telegram_user_id=i + 100, chat_id=i + 100)
            for i in range(99)])
        self.assertEqual(collect_chronicle_events()["telegram"].created, [])
        MagicscoreTelegramSubscriber.objects.create(telegram_user_id=999, chat_id=999, is_active=False)
        result = collect_chronicle_events()
        self.assertEqual(result["telegram"].created, ["telegram_users_100"])
        entry = ChronicleEntry.objects.get(event_key="telegram_users_100")
        self.assertEqual(entry.visibility, ChronicleEntry.Visibility.PUBLIC)
        self.assertEqual(entry.facts["current_customers"], 100)
        self.assertEqual(entry.facts["count_scope"], "all_registered_non_admin_customers")

    def test_reconciles_only_collector_owned_prediction_and_preserves_event_data(self):
        self.make_snapshots(100)
        collect_chronicle_events()
        milestone = ChronicleEntry.objects.get(event_key="prediction_settled_100")
        original = {field: getattr(milestone, field) for field in
                    ("facts", "metrics", "occurred_at", "source_type", "source_ref",
                     "event_key", "created_at", "updated_at")}
        ChronicleEntry.objects.filter(pk=milestone.pk).update(visibility=ChronicleEntry.Visibility.INTERNAL)
        unrelated = ChronicleEntry.objects.create(
            event_key="manual_internal_note", occurred_at=timezone.now(),
            category=ChronicleEntry.Category.SYSTEM, title="Internal note")
        first = collect_chronicle_events()
        self.assertEqual(first["prediction"].updated, ["prediction_settled_100"])
        self.assertEqual(first["prediction"].created, [])
        milestone.refresh_from_db()
        self.assertEqual(milestone.visibility, ChronicleEntry.Visibility.PUBLIC)
        for field, value in original.items():
            self.assertEqual(getattr(milestone, field), value)
        unrelated.refresh_from_db()
        self.assertEqual(unrelated.visibility, ChronicleEntry.Visibility.INTERNAL)

        second = collect_chronicle_events()
        self.assertEqual(second["prediction"].updated, [])
        self.assertEqual(second["prediction"].already_exists, ["prediction_settled_100"])

    def test_matching_event_key_without_collector_provenance_stays_internal(self):
        self.make_snapshots(100)
        collision = ChronicleEntry.objects.create(
            event_key="prediction_settled_100", occurred_at=timezone.now(),
            category=ChronicleEntry.Category.SYSTEM, title="Internal collision")
        result = collect_chronicle_events()
        self.assertEqual(result["prediction"].updated, [])
        self.assertEqual(result["prediction"].already_exists, ["prediction_settled_100"])
        collision.refresh_from_db()
        self.assertEqual(collision.visibility, ChronicleEntry.Visibility.INTERNAL)

    def test_dry_run_reports_reconciliation_with_zero_writes(self):
        self.make_snapshots(100)
        collect_chronicle_events()
        milestone = ChronicleEntry.objects.get(event_key="prediction_settled_100")
        ChronicleEntry.objects.filter(pk=milestone.pk).update(visibility=ChronicleEntry.Visibility.INTERNAL)

        output = StringIO()
        with CaptureQueriesContext(connection) as queries:
            call_command("collect_magicscore_chronicle", "--dry-run", stdout=output)
        self.assertIn("would_update: 1", output.getvalue())
        self.assertIn("prediction_settled_100", output.getvalue())
        self.assertFalse(any(query["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
                             for query in queries.captured_queries))
        milestone.refresh_from_db()
        self.assertEqual(milestone.visibility, ChronicleEntry.Visibility.INTERNAL)

    def test_release_helper_is_idempotent(self):
        first, created = record_release(event_key="release_091", title="Model 0.9.1", version="0.9.1",
                                        facts={"artifact": "released"})
        second, created_again = record_release(event_key="release_091", title="Changed title", version="0.9.1")
        self.assertTrue(created)
        self.assertFalse(created_again)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(second.facts, {"artifact": "released", "version": "0.9.1"})
