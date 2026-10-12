from datetime import timedelta
from unittest.mock import Mock, patch

from django.db import connection
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import (
    MagicscorePredictionSnapshot, MagicscoreTelegramDelivery,
    MagicscoreTelegramSubscriber,
)
from predictions.services.telegram_delivery_audit import build_telegram_sent_audit, _bucket
from predictions.management.commands.notify_magicscore_telegram import Command as NotifyCommand
from data_collector.services.magicscore_strategy_audits import run_audit
from data_collector.notifications.telegram import TelegramUnreachableError


class TelegramDeliveryAuditTests(TestCase):
    def setUp(self):
        league = Tournament.objects.create(name="Test League")
        season = Season.objects.create(name="2026", tournament=league)
        home = Team.objects.create(name="Home")
        away = Team.objects.create(name="Away")
        kickoff = timezone.now() + timedelta(days=1)
        match = Match.objects.create(
            tournament=league, season=season, home_team=home, away_team=away,
            start_timestamp=kickoff, status="scheduled",
        )
        generated = kickoff - timedelta(hours=2)
        values = dict(
            match=match, model_version="magicscore_1x2_v0.9.1",
            kickoff=kickoff, generated_at=generated,
            data_cutoff=generated - timedelta(minutes=1),
            artifact_fit_cutoff=generated - timedelta(days=1),
            p_home=.6, p_draw=.2, p_away=.2, predicted_outcome="H",
            confidence=.6, high_confidence=False, hc_threshold=.75,
            ad_p_home=.6, ad_p_draw=.2, ad_p_away=.2,
            ad_lambda_home=1.2, ad_lambda_away=.8,
            sos_p_home=.6, sos_p_draw=.2, sos_p_away=.2,
            sos_lambda_home=1.2, sos_lambda_away=.8,
            direct_p_home=.6, direct_p_draw=.2, direct_p_away=.2,
        )
        self.snapshot = MagicscorePredictionSnapshot.objects.create(
            snapshot_label="PROSPECTIVE", **values,
        )
        MagicscorePredictionSnapshot.objects.filter(pk=self.snapshot.pk).update(
            settlement_status="SETTLED", settled=True, correct=True,
        )
        self.second = MagicscorePredictionSnapshot.objects.create(
            snapshot_label="SECOND", **values,
        )
        self.users = [
            MagicscoreTelegramSubscriber.objects.create(
                pk=10 + i, telegram_user_id=100 + i, chat_id=100 + i,
            ) for i in range(2)
        ]
        for user in self.users:
            MagicscoreTelegramDelivery.objects.create(
                subscriber=user, snapshot=self.snapshot,
                prediction_sent_at=timezone.now(), prediction_message_id=500,
            )
        MagicscoreTelegramDelivery.objects.create(
            subscriber=self.users[0], snapshot=self.second,
        )

    def test_sent_only_unique_prediction_accuracy_and_read_only(self):
        writes = []
        def guard(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
                writes.append(sql)
                raise AssertionError("Audit attempted a database write")
            return execute(sql, params, many, context)
        with connection.execute_wrapper(guard):
            output = build_telegram_sent_audit()
        self.assertFalse(writes)
        self.assertIn("Total Telegram deliveries: 2", output)
        self.assertIn("Distinct recorded prediction messages: 2", output)
        self.assertIn("Unique predictions: 1", output)
        self.assertIn("Recipients: 2", output)
        self.assertIn("wins=1 losses=0", output)
        self.assertIn("historical N/A 2", output)
        self.assertIn("Settled deliveries eligible for result: 2", output)
        self.assertIn("Missing result delivery: 2", output)

    def test_all_canonical_reports_are_read_only(self):
        def guard(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
                raise AssertionError("Audit attempted a database write")
            return execute(sql, params, many, context)
        with connection.execute_wrapper(guard):
            for key in ("v091", "express", "goal_market", "telegram"):
                self.assertTrue(run_audit(key))

    def test_result_coverage_and_unique_roi(self):
        first = MagicscoreTelegramDelivery.objects.get(subscriber=self.users[0], snapshot=self.snapshot)
        first.result_sent_at = timezone.now()
        first.result_message_id = 700
        first.result_reply_to_message_id = 500
        first.predicted_outcome_odds_at_send = 2.5
        first.save()
        second = MagicscoreTelegramDelivery.objects.get(subscriber=self.users[1], snapshot=self.snapshot)
        second.predicted_outcome_odds_at_send = 3.0
        second.save()
        MagicscoreTelegramDelivery.objects.filter(subscriber=self.users[0], snapshot=self.second).update(
            prediction_sent_at=timezone.now(), prediction_message_id=501,
        )
        output = build_telegram_sent_audit()
        self.assertIn("Prediction deliveries still unresolved: 1", output)
        self.assertIn("Settled deliveries eligible for result: 2", output)
        self.assertIn("Result delivered: 1", output)
        self.assertIn("Missing result delivery: 1", output)
        self.assertIn("Result delivery coverage: 50.00%", output)
        self.assertIn("hit_rate=100.00% valid_odds=1 avg_odds=2.500 profit=+1.50 ROI=150.00%", output)
        self.assertIn("Verified reply reference: 1", output)

    def test_bucket_boundaries(self):
        values = ((.49, "<0.50"), (.50, "0.50–<0.60"), (.60, "0.60–<0.65"),
                  (.65, "0.65–<0.70"), (.70, "0.70–<0.745"),
                  (.745, "0.745–<0.80"), (.80, ">=0.80"))
        for value, expected in values:
            self.assertEqual(_bucket(value), expected)

    def test_void_and_pending_do_not_inflate_roi(self):
        MagicscoreTelegramDelivery.objects.filter(snapshot=self.snapshot).update(
            predicted_outcome_odds_at_send=2.0,
        )
        MagicscoreTelegramDelivery.objects.filter(subscriber=self.users[0], snapshot=self.second).update(
            prediction_sent_at=timezone.now(), predicted_outcome_odds_at_send=3.0,
        )
        output = build_telegram_sent_audit()
        self.assertIn("unique=2 pending=1 settled=1", output)
        self.assertIn("valid_odds=1 avg_odds=2.000 profit=+1.00 ROI=100.00%", output)
        MagicscorePredictionSnapshot.objects.filter(pk=self.second.pk).update(settlement_status="VOID")
        output = build_telegram_sent_audit()
        self.assertIn("unique=2 pending=0 settled=1 wins=1 losses=0 void=1", output)
        self.assertIn("ROI=100.00%", output)

    def test_successful_send_persists_effective_plan_and_odds(self):
        user = self.users[0]
        user.plan = "pro"
        user.save()
        MagicscoreTelegramDelivery.objects.filter(snapshot=self.snapshot).delete()
        MagicscorePredictionSnapshot.objects.filter(pk=self.snapshot.pk).update(
            settlement_status="PENDING", settled=False, correct=None,
            generated_at=timezone.now() - timedelta(hours=1),
            data_cutoff=timezone.now() - timedelta(hours=2),
        )
        command = NotifyCommand()
        command.stdout = Mock()
        with patch("predictions.management.commands.notify_magicscore_telegram.telegram_market",
                   return_value={"odds": 2.25}), patch(
                   "predictions.management.commands.notify_magicscore_telegram.send_message",
                   return_value={"message_id": 900}):
            command.process_subscriber(token="fake", subscriber=user, dry_run=False)
        row = MagicscoreTelegramDelivery.objects.get(subscriber=user, snapshot=self.snapshot)
        self.assertEqual(row.plan_at_send, "pro")
        self.assertEqual(row.access_at_send, "pro")
        self.assertEqual(row.predicted_outcome_odds_at_send, 2.25)
        self.assertEqual(row.prediction_message_id, 900)
        self.assertIsNotNone(row.prediction_sent_at)
        user.refresh_from_db()
        self.assertTrue(user.is_reachable)

    def test_loss_and_admin_exclusion(self):
        MagicscoreTelegramDelivery.objects.filter(snapshot=self.snapshot).update(
            predicted_outcome_odds_at_send=2.5,
        )
        MagicscorePredictionSnapshot.objects.filter(pk=self.second.pk).update(
            settlement_status="SETTLED", settled=True, correct=False,
        )
        MagicscoreTelegramDelivery.objects.filter(subscriber=self.users[0], snapshot=self.second).update(
            prediction_sent_at=timezone.now(), predicted_outcome_odds_at_send=2.0,
        )
        admin = MagicscoreTelegramSubscriber.objects.create(
            pk=2, telegram_user_id=999, chat_id=999, is_admin=False,
        )
        MagicscoreTelegramDelivery.objects.create(
            subscriber=admin, snapshot=self.second, prediction_sent_at=timezone.now(),
            plan_at_send="pro", predicted_outcome_odds_at_send=9.0,
        )
        output = build_telegram_sent_audit()
        self.assertIn("Total Telegram deliveries: 3", output)
        self.assertIn("Unique predictions: 2", output)
        self.assertIn("wins=1 losses=1", output)
        self.assertIn("hit_rate=50.00% valid_odds=2 avg_odds=2.250 profit=+0.50 ROI=25.00%", output)
        self.assertIn("PRO 0", output)

    def test_result_send_persists_confirmed_reply_metadata(self):
        user = self.users[0]
        user.plan = "pro"
        user.save()
        MagicscoreTelegramDelivery.objects.filter(subscriber=user, snapshot=self.snapshot).update(
            prediction_sent_at=timezone.now(), prediction_message_id=500,
        )
        command = NotifyCommand()
        command.stdout = Mock()
        with patch("predictions.management.commands.notify_magicscore_telegram.send_message",
                   return_value={"message_id": 701, "reply_to_message": {"message_id": 500}}) as send:
            command.process_subscriber(token="fake", subscriber=user, dry_run=False)
        row = MagicscoreTelegramDelivery.objects.get(subscriber=user, snapshot=self.snapshot)
        self.assertIsNotNone(row.result_sent_at)
        self.assertEqual(row.result_message_id, 701)
        self.assertEqual(row.result_reply_to_message_id, 500)
        self.assertEqual(send.call_args.kwargs["reply_to_message_id"], 500)
        user.refresh_from_db()
        self.assertTrue(user.is_reachable)

    def test_definitive_send_rejection_marks_unreachable(self):
        user = self.users[0]
        user.plan = "pro"
        user.save()
        MagicscoreTelegramDelivery.objects.filter(subscriber=user, snapshot=self.snapshot).update(
            prediction_sent_at=None,
        )
        MagicscorePredictionSnapshot.objects.filter(pk=self.snapshot.pk).update(
            settlement_status="PENDING", settled=False, correct=None,
            generated_at=timezone.now() - timedelta(hours=1),
            data_cutoff=timezone.now() - timedelta(hours=2),
        )
        command = NotifyCommand()
        command.stdout = Mock()
        with patch("predictions.management.commands.notify_magicscore_telegram.telegram_market",
                   return_value={"odds": 2.25}), patch(
                   "predictions.management.commands.notify_magicscore_telegram.send_message",
                   side_effect=TelegramUnreachableError("unavailable")):
            with self.assertRaises(TelegramUnreachableError):
                command.process_subscriber(token="fake", subscriber=user, dry_run=False)
        user.refresh_from_db()
        self.assertFalse(user.is_reachable)
        self.assertEqual(user.user_events.filter(event_type="bot_blocked").count(), 1)
