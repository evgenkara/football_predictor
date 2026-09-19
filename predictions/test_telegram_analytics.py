from unittest.mock import Mock, patch

from django.test import TestCase, override_settings

from data_collector.services.telegram_control import TelegramControlBot
from predictions.management.commands.magicscore_predictions_bot import Command, TelegramAPI, news_to_bot_url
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

    @override_settings(MAGICSCORE_NEWS_CHANNEL_URL="https://t.me/magicscore_news")
    def test_news_button_and_first_touch_on_normal_start(self):
        self.start(702, "magicscore_news")
        self.start(701, message_id=2)
        attributed = self.api.send.call_args_list[0]
        normal = self.api.send.call_args_list[1]
        for sent in (normal, attributed):
            self.assertIn("Welcome to Magicscore", sent.args[1])
            self.assertIn("PLUS has been activated free", sent.args[1])
            self.assertEqual(sent.kwargs["reply_markup"], {"inline_keyboard": [[
                {"text": "📢 Magicscore News", "url": "https://t.me/magicscore_news"}
            ]]})
        source_user = MagicscoreTelegramSubscriber.objects.get(telegram_user_id=702)
        self.assertEqual((source_user.acquisition_source, source_user.acquisition_campaign),
                         ("magicscore_news", ""))
        self.assertEqual(source_user.plan, MagicscoreTelegramSubscriber.Plan.PLUS)
        self.assertEqual(source_user.user_events.filter(event_type="news_channel_clicked").count(), 0)
        self.assertIn("magicscore_news | 1 | 1 | 1 | 0", analytics.sources())

        self.start(702, "facebook", message_id=3)
        source_user.refresh_from_db()
        self.assertEqual(source_user.acquisition_source, "magicscore_news")
        self.assertEqual(source_user.user_events.filter(event_type="trial_started").count(), 1)
        self.assertNotIn("facebook |", analytics.sources())

    @override_settings(MAGICSCORE_NEWS_CHANNEL_URL="")
    def test_unconfigured_news_does_not_break_start(self):
        self.start(703)
        sent = self.api.send.call_args
        self.assertIn("Welcome to Magicscore", sent.args[1])
        self.assertNotIn("reply_markup", sent.kwargs)
        self.assertEqual(MagicscoreTelegramSubscriber.objects.get(telegram_user_id=703).acquisition_source, "")

    @override_settings(MAGICSCORE_BOT_PUBLIC_URL="https://t.me/MagicscoreBot/?ref=channel&start=old")
    def test_canonical_news_to_bot_url_preserves_other_query_parameters(self):
        self.assertEqual(news_to_bot_url(),
                         "https://t.me/MagicscoreBot?ref=channel&start=magicscore_news")

    @override_settings(MAGICSCORE_BOT_PUBLIC_URL="")
    def test_unconfigured_public_bot_url_is_safe(self):
        self.assertEqual(news_to_bot_url(), "")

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

    def test_control_sources_uses_generic_acquisition_report(self):
        self.start(704, "magicscore_news")
        notifier = Mock()
        notifier.is_authorized.return_value = True
        TelegramControlBot(notifier).handle_update({"message": {
            "from": {"id": 1}, "chat": {"id": 1}, "text": "/sources",
        }})
        self.assertIn("magicscore_news | 1 | 1 | 1 | 0", notifier.send.call_args.args[0])

    def test_inbound_message_and_callback_restore_reachability_once(self):
        self.start(401)
        row = MagicscoreTelegramSubscriber.objects.get(telegram_user_id=401)
        analytics.mark_subscriber_unreachable(row)
        self.command.handle_update(self.api, {
            "update_id": 2, "message": {"message_id": 2,
                "chat": {"id": 401, "type": "private"}, "from": {"id": 401}, "text": "/status"},
        })
        row.refresh_from_db()
        self.assertTrue(row.is_reachable)
        self.assertEqual(row.user_events.filter(event_type="bot_unblocked").count(), 1)
        analytics.mark_subscriber_unreachable(row)
        self.command.handle_callback_query(self.api, {"id": "cb-401", "from": {"id": 401}, "data": "unknown"})
        row.refresh_from_db()
        self.assertTrue(row.is_reachable)
        self.assertEqual(row.user_events.filter(event_type="bot_unblocked").count(), 2)

    def test_outbound_success_forbidden_and_transient(self):
        row = MagicscoreTelegramSubscriber.objects.create(telegram_user_id=501, chat_id=501)
        api = TelegramAPI("fake")
        try:
            with patch.object(api, "call", return_value={"message_id": 1}):
                api.send(501, "hello")
            row.refresh_from_db()
            self.assertTrue(row.is_reachable)
            with patch.object(api, "call", side_effect=RuntimeError(
                "Telegram API sendMessage failed: 403 Forbidden: bot was blocked by the user")):
                with self.assertRaises(RuntimeError):
                    api.send(501, "hello")
            row.refresh_from_db()
            self.assertFalse(row.is_reachable)
            self.assertEqual(row.user_events.filter(event_type="bot_blocked").count(), 1)
            with patch.object(api, "call", side_effect=TimeoutError("network timeout")):
                with self.assertRaises(TimeoutError):
                    api.send(501, "hello")
            row.refresh_from_db()
            self.assertFalse(row.is_reachable)
            self.assertEqual(row.user_events.filter(event_type="bot_blocked").count(), 1)
        finally:
            api.close()

    def test_reachability_persistence_failure_is_best_effort(self):
        row = MagicscoreTelegramSubscriber.objects.create(telegram_user_id=601, chat_id=601)
        api = TelegramAPI("fake")
        try:
            with patch.object(analytics.MagicscoreTelegramSubscriber.objects, "filter", side_effect=RuntimeError("db")):
                analytics.mark_subscriber_reachable(row)
            with patch.object(analytics.MagicscoreTelegramSubscriber.objects, "filter") as lookup:
                lookup.return_value.exclude.side_effect = RuntimeError("db")
                with patch.object(api, "call", return_value={"message_id": 1}):
                    self.assertEqual(api.send(601, "hello"), {"message_id": 1})
        finally:
            api.close()
