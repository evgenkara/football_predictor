"""Control audit routing without live Telegram or strategy queries."""

from unittest.mock import Mock, patch

from django.test import SimpleTestCase

from data_collector.services.telegram_control import TelegramControlBot
from data_collector.services.magicscore_strategy_audits import run_audit

CONTROL = "data_collector.services.telegram_control."
REPORTS = "data_collector.services.magicscore_strategy_audits."


def message(text, user=101, chat=202):
    return {"message": {"from": {"id": user}, "chat": {"id": chat}, "text": text}}


def callback(data, user=101, chat=202):
    return {"callback_query": {"id": "callback-1", "from": {"id": user},
                               "message": {"chat": {"id": chat}}, "data": data}}


class AuditRoutingTests(SimpleTestCase):
    def setUp(self):
        self.notifier = Mock()
        self.notifier.is_authorized.side_effect = lambda user, chat: user == 101 and chat == 202
        self.notifier.send.return_value = True
        self.notifier.send_document.return_value = True
        self.bot = TelegramControlBot(self.notifier)

    def test_menu_and_authorization(self):
        self.bot.handle_update(message("/audit", user=999))
        self.bot.handle_update(callback("audit:v091", user=999))
        self.notifier.send_buttons.assert_not_called()
        self.notifier.answer_callback.assert_not_called()
        with patch(CONTROL + "run_audit") as report:
            self.bot.handle_update(message("/audit"))
            self.assertEqual([row[0]["callback_data"] for row in self.notifier.send_buttons.call_args.args[1]],
                             ["audit:v091", "audit:express", "audit:goal_market", "audit:telegram", "audit:all"])
            self.bot.handle_update(callback("audit:bogus"))
            report.assert_not_called()

    def test_direct_and_callback_share_fixed_reports(self):
        expected = {"/audit_v091": "v091", "/audit_express": "express",
                    "/audit_goal_market": "goal_market", "/audit_telegram": "telegram"}
        with patch(CONTROL + "run_audit", return_value="short report") as report:
            for command, key in expected.items():
                self.bot.handle_update(message(command))
                self.bot.audit_recent.clear()
                self.bot.handle_update(callback("audit:" + key))
                self.assertEqual(report.call_args.args, (key,))
                self.bot.audit_recent.clear()
            self.assertEqual(report.call_count, 8)
            self.assertEqual(self.notifier.answer_callback.call_count, 4)

    def test_all_continues_after_failure_and_redacts_error(self):
        def audit(key):
            if key == "express":
                raise RuntimeError("secret-token")
            return key + " report"
        with patch(CONTROL + "run_audit", side_effect=audit) as report:
            self.bot.handle_update(message("/audit_all"))
        self.assertEqual([item.args[0] for item in report.call_args_list],
                         ["v091", "express", "goal_market", "telegram"])
        sent = "\n".join(item.args[0] for item in self.notifier.send.call_args_list)
        self.assertIn("❌ EXPRESS SHADOW failed", sent)
        self.assertIn("✅ TELEGRAM SENT completed", sent)
        self.assertNotIn("secret-token", sent)

    def test_long_output_document_is_complete_and_duplicate_is_throttled(self):
        output = "long line\n" * 600
        with patch(CONTROL + "run_audit", return_value=output) as report:
            self.bot.handle_update(message("/audit_v091"))
            self.bot.handle_update(message("/audit_v091"))
        report.assert_called_once_with("v091")
        self.assertEqual(self.notifier.send_document.call_args.args[1], output)
        self.assertIn("magicscore_v091_audit_", self.notifier.send_document.call_args.args[0])

    def test_fixed_command_mapping(self):
        with patch(REPORTS + "call_command") as command, patch(REPORTS + "build_telegram_sent_audit", return_value="sent") as telegram:
            for key, name in (("v091", "report_magicscore_v091"),
                              ("express", "report_magicscore_express_shadow"),
                              ("goal_market", "report_magicscore_goal_market_v1")):
                run_audit(key)
                self.assertEqual(command.call_args.args, (name,))
            self.assertEqual(run_audit("telegram"), "sent")
            telegram.assert_called_once_with()
            with self.assertRaises(ValueError):
                run_audit("migrate")
            self.assertEqual(command.call_count, 3)
