from unittest.mock import Mock, patch

from django.test import TestCase

from data_collector.services.telegram_control import TelegramControlBot
from predictions.management.commands.magicscore_predictions_bot import Command
from predictions.models import MagicscoreTelegramPayment, MagicscoreTelegramSubscriber, MagicscoreTelegramUserEvent
from predictions.services import telegram_analytics as analytics


class TelegramAnalyticsTests(TestCase):
    def setUp(self):
        self.command = Command()
        self.command.stdout = Mock()
        self.api = Mock()

    def start(self, user, payload="", message_id=1):
        self.command.handle_update(self.api, {
            "update_id": message_id,
            "message": {"message_id": message_id, "chat": {"id": user, "type": "private"},
                        "from": {"id": user, "language_code": "en"},
                        "text": f"/start {payload}".strip()},
        })

    def test_start_attribution_first_touch_and_events(self):
        self.start(101, "tg_channel_001--autumn")
        self.start(101, "facebook", message_id=2)
        row = MagicscoreTelegramSubscriber.objects.get(telegram_user_id=101)
        self.assertEqual((row.acquisition_source, row.acquisition_campaign), ("tg_channel_001", "autumn"))
        self.assertEqual(list(row.user_events.values_list("event_type", flat=True)),
                         ["bot_started", "trial_started", "bot_started"])
        self.assertEqual(row.user_events.last().source, "facebook")
        self.assertEqual(analytics.parse_start_parameter("/start forum_001"), "forum_001")
        self.assertEqual(analytics.parse_start_parameter("/start bad/source"), "")

    def test_first_unknown_stays_unknown_and_failure_does_not_break_start(self):
        with patch.object(MagicscoreTelegramUserEvent.objects, "create", side_effect=RuntimeError("db error")):
            self.start(102)
        self.start(102, "facebook", message_id=2)
        self.assertEqual(MagicscoreTelegramSubscriber.objects.get(telegram_user_id=102).acquisition_source, "")
        self.api.send.assert_called()

    def test_admin_exclusion_stats_and_sources(self):
        admin = MagicscoreTelegramSubscriber.objects.create(pk=2, telegram_user_id=2, chat_id=2, is_admin=True)
        self.start(201, "facebook")
        self.start(202, "facebook", message_id=2)
        analytics.record_event(admin, "bot_started")
        self.assertEqual(admin.user_events.count(), 0)
        overview = analytics.stats()
        self.assertIn("total 2", overview)
        self.assertIn("reachable 2", overview)
        self.assertIn("DAU 2", overview)
        self.assertIn("PLUS trial/promo 2", overview)
        self.assertIn("facebook | 2 | 2 | 2 | 0", analytics.sources())
        payer = MagicscoreTelegramSubscriber.objects.get(telegram_user_id=201)
        MagicscoreTelegramPayment.objects.create(
            subscriber=payer, plan="plus", stars_amount=100,
            invoice_payload="test", telegram_payment_charge_id="charge-1",
        )
        payer.plan = "plus"
        payer.save()
        self.assertIn("facebook | 2 | 2 | 1 | 1", analytics.sources())
        self.assertIn("ever paid 1/2 (50.0%)", analytics.stats())

    def test_reachability_and_events(self):
        self.start(301)
        row = MagicscoreTelegramSubscriber.objects.get(telegram_user_id=301)
        for old, new in (("member", "kicked"), ("kicked", "member")):
            self.command.handle_update(self.api, {"my_chat_member": {
                "chat": {"id": 301, "type": "private"},
                "old_chat_member": {"status": old}, "new_chat_member": {"status": new},
            }})
            row.refresh_from_db()
            self.assertEqual(row.is_reachable, new == "member")
        self.assertEqual(list(row.user_events.values_list("event_type", flat=True))[-2:],
                         ["bot_blocked", "bot_unblocked"])

    def test_control_stats_authorization(self):
        notifier = Mock()
        notifier.is_authorized.side_effect = lambda user, chat: user == 1 and chat == 1
        bot = TelegramControlBot(notifier)
        def update(user):
            return {"message": {"from": {"id": user}, "chat": {"id": 1}, "text": "/stats"}}
        bot.handle_update(update(9))
        notifier.send.assert_not_called()
        bot.handle_update(update(1))
        self.assertIn("USERS", notifier.send.call_args.args[0])
