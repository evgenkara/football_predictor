from datetime import timedelta

from django.db import connection
from django.test import TestCase
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from predictions.models import (
    MagicscorePredictionSnapshot, MagicscoreTelegramDelivery,
    MagicscoreTelegramSubscriber,
)
from predictions.services.telegram_delivery_audit import build_telegram_sent_audit
from data_collector.services.magicscore_strategy_audits import run_audit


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
        self.assertIn("FREE/PLUS/PRO at send time: N/A", output)

    def test_all_canonical_reports_are_read_only(self):
        def guard(execute, sql, params, many, context):
            if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
                raise AssertionError("Audit attempted a database write")
            return execute(sql, params, many, context)
        with connection.execute_wrapper(guard):
            for key in ("v091", "express", "goal_market", "telegram"):
                self.assertTrue(run_audit(key))
