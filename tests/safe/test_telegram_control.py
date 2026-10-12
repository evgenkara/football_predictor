"""No live HTTP, PostgreSQL or desktop access."""
import io
from datetime import date
import logging
import os
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from data_collector.notifications.telegram import TelegramError, TelegramNotifier
from data_collector.services.telegram_control import (
    CONTROL_COMMANDS,
    HELP,
    TelegramControlBot,
    build_model_arena_report,
    build_m17_v3_report,
    build_markets_report,
    build_express_v11_report,
    send_screen,
    send_text_chunks,
    split_telegram_text,
)
from data_collector.services import telegram_reports as reports

CONTROL = "data_collector.services.telegram_control."
TRANSPORT = "data_collector.notifications.telegram."


def update(text="/help", user=101, chat=202, number=1):
    return {"update_id": number, "message": {
        "from": {"id": user}, "chat": {"id": chat}, "text": text,
    }}


class TelegramTests(SimpleTestCase):
    def setUp(self):
        self.notifier = TelegramNotifier(token="test-token", chat_id="202", allowed_user_ids="101")
        self.notifier.send = Mock(return_value=True)
        self.notifier.send_photo = Mock(return_value=True)
        self.notifier.send_buttons = Mock(return_value=True)
        self.bot = TelegramControlBot(self.notifier)

    def test_authorization_fails_closed(self):
        self.assertTrue(self.notifier.is_authorized(101, 202))
        for user, chat in ((102, 202), (101, 203), (None, 202), ("101", 202), (True, 202)):
            self.assertFalse(self.notifier.is_authorized(user, chat))
        with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USER_IDS": ""}):
            self.assertFalse(TelegramNotifier().is_authorized(101, 202))

    def test_control_command_menu(self):
        expected = (
            "help", "status", "screen", "report", "arena", "m17", "markets", "express", "stats", "growth", "plans",
            "activity", "funnel", "sources", "audit", "audit_v091",
            "audit_express", "audit_goal_market", "audit_telegram", "audit_all",
        )
        names = tuple(command for command, _ in CONTROL_COMMANDS)
        self.assertEqual(names, expected)
        self.assertEqual(len(names), len(set(names)))
        for command, description in CONTROL_COMMANDS:
            self.assertIn(f"/{command} — {description}", HELP)
            self.assertLessEqual(len(description), 256)

    def test_authorized_commands(self):
        with patch(CONTROL + "send_screen") as screen, patch(CONTROL + "build_status", return_value="status") as status, patch(CONTROL + "build_api_football_report", return_value="report") as report, patch(CONTROL + "build_prediction_performance_report", return_value="predictions"), patch(CONTROL + "telegram_analytics.stats", return_value="stats"):
            for command in ("/help", "/screen", "/status", "/report"):
                self.bot.handle_update(update(command))
            screen.assert_called_once_with(self.notifier)
            status.assert_called_once_with()
            report.assert_called_once_with()
            self.assertEqual(self.notifier.send.call_count, 4)

    def test_arena_command_uses_fixed_report_builder(self):
        with patch(
            CONTROL + "build_model_arena_report",
            return_value="MAGICSCORE MODEL ARENA",
        ) as builder, patch(
            CONTROL + "send_text_chunks",
            return_value=True,
        ) as sender:
            self.bot.handle_update(update("/arena"))

        builder.assert_called_once_with()
        sender.assert_called_once_with(
            self.notifier,
            "MAGICSCORE MODEL ARENA",
        )

    def test_arena_builder_calls_management_command_in_process(self):
        def fake_call(command, **kwargs):
            self.assertEqual(command, "report_magicscore_arena")
            kwargs["stdout"].write("ARENA REPORT\n")

        with patch(
            CONTROL + "call_command",
            side_effect=fake_call,
        ) as command:
            result = build_model_arena_report()

        command.assert_called_once()
        self.assertEqual(result, "ARENA REPORT")

    def test_m17_command_uses_fixed_report_builder(self):
        with patch(
            CONTROL + "build_m17_v3_report",
            return_value="MAGICSCORE M17-v3 REPORT",
        ) as builder, patch(
            CONTROL + "send_text_chunks",
            return_value=True,
        ) as sender:
            self.bot.handle_update(update("/m17"))

        builder.assert_called_once_with()
        sender.assert_called_once_with(
            self.notifier,
            "MAGICSCORE M17-v3 REPORT",
        )

    def test_m17_builder_calls_management_command_in_process(self):
        def fake_call(command, **kwargs):
            self.assertEqual(
                command,
                "report_magicscore_m17_v3_shadow",
            )
            kwargs["stdout"].write("M17 REPORT\n")

        with patch(
            CONTROL + "call_command",
            side_effect=fake_call,
        ) as command:
            result = build_m17_v3_report()

        command.assert_called_once()
        self.assertEqual(result, "M17 REPORT")

    def test_markets_command_uses_fixed_report_builder(self):
        with patch(
            CONTROL + "build_markets_report",
            return_value="MARKETS REPORT",
        ) as builder, patch(
            CONTROL + "send_text_chunks",
            return_value=True,
        ) as sender:
            self.bot.handle_update(update("/markets"))

        builder.assert_called_once_with()
        sender.assert_called_once_with(
            self.notifier,
            "MARKETS REPORT",
        )


    def test_markets_builder_calls_management_command_in_process(self):
        calls = []

        def fake_call(command, **kwargs):
            calls.append(command)

            kwargs["stdout"].write(
                f"{command} REPORT\n"
            )

        with patch(
            CONTROL + "call_command",
            side_effect=fake_call,
        ):
            result = build_markets_report()

        self.assertEqual(
            calls,
            [
                "report_magicscore_candidate_matrix_predictability",
                "report_magicscore_unified_market_pairwise_v2",
                "report_magicscore_value_router_v1",
                "report_magicscore_express_router_v1",
                "report_magicscore_express_router_v11",
            ],
        )

        self.assertIn(
            "candidate_matrix",
            result,
        )

        self.assertIn(
            "pairwise_v2",
            result,
        )

        self.assertIn(
            "value_router_v1",
            result,
        )

    def test_express_command_uses_fixed_builder(self):
        with patch(CONTROL + "build_express_v11_report", return_value="SHADOW") as builder, \
             patch(CONTROL + "send_text_chunks", return_value=True) as sender:
            self.bot.handle_update(update("/express"))
        builder.assert_called_once_with()
        sender.assert_called_once_with(self.notifier, "SHADOW")

    def test_express_builder_refreshes_official_report(self):
        report = {"experiment": "express_router_v1_1", "performance": {},
                  "strategies": {}}
        with patch(CONTROL + "call_command") as command, \
             patch(CONTROL + "json.loads", return_value=report), \
             patch(CONTROL + "format_report", return_value="STATUS") as render, \
             patch(CONTROL + "EXPRESS_V11_REPORT_JSON") as path:
            path.read_text.return_value = "{}"
            self.assertEqual(build_express_v11_report(), "STATUS")
        self.assertEqual(command.call_args.args[0],
                         "report_magicscore_express_router_v11")
        render.assert_called_once_with(report)

    def test_arena_long_report_is_split_safely(self):
        text = "\n".join(
            f"MODEL {index:03d} " + ("x" * 90)
            for index in range(120)
        )

        chunks = split_telegram_text(
            text,
            limit=3500,
        )

        self.assertGreater(
            len(chunks),
            1,
        )

        for chunk in chunks:
            self.assertLessEqual(
                len(chunk.encode("utf-16-le")) // 2,
                3500,
            )

        self.notifier.send.reset_mock()
        self.assertTrue(
            send_text_chunks(
                self.notifier,
                text,
            )
        )
        self.assertEqual(
            self.notifier.send.call_count,
            len(split_telegram_text(text)),
        )

    def test_unauthorized_has_no_side_effects(self):
        with patch(CONTROL + "send_screen") as screen, patch(CONTROL + "build_status") as status, patch(CONTROL + "build_api_football_report") as report:
            for user, chat in ((102, 202), (101, 999)):
                for command, _ in CONTROL_COMMANDS:
                    self.bot.handle_update(update(f"/{command}", user, chat))
            for mock in (screen, status, report, self.notifier.send, self.notifier.send_photo,
                         self.notifier.send_buttons):
                mock.assert_not_called()

    def test_malformed_and_unknown(self):
        for value in (None, [], {}, {"message": []}, {"message": {"from": []}}, update(None), update("")):
            self.bot.handle_update(value)
        self.notifier.send.assert_not_called()
        self.bot.handle_update(update("/exec rm"))
        self.notifier.send.assert_called_once_with("Unknown command. Use /help.")

    def test_offsets_duplicates_and_poison_messages(self):
        self.notifier.get_updates = Mock(return_value=[None, {"update_id": "4"},
            update(number=4), update(number=4), {"update_id": 5, "message": []}])
        self.bot.poll_once()
        self.assertEqual(self.bot.offset, 6)
        self.notifier.send.assert_called_once()
        self.notifier.get_updates.return_value = []
        self.bot.poll_once()
        self.notifier.get_updates.assert_called_with(offset=6, timeout=30)

    def test_command_failure_does_not_block_next_update(self):
        self.notifier.get_updates = Mock(return_value=[update("/report"), update(number=2)])
        with patch(CONTROL + "build_api_football_report", side_effect=RuntimeError("secret")):
            self.bot.poll_once()
        self.assertEqual(self.bot.offset, 3)
        self.assertEqual(self.notifier.send.call_count, 2)
        self.assertNotIn("secret", str(self.notifier.send.call_args_list))

    def test_temporary_failure_retries_then_stops(self):
        stop = Mock()
        stop.is_set.side_effect = [False, False, True]
        bot = TelegramControlBot(self.notifier, stop)
        with patch.object(bot, "poll_once", side_effect=[TelegramError("failed"), None]) as poll:
            bot.run()
        self.assertEqual(poll.call_count, 2)
        self.assertEqual([c.args[0] for c in stop.wait.call_args_list], [5, 0.5])

    def test_keyboard_interrupt(self):
        with patch.object(self.bot, "poll_once", side_effect=KeyboardInterrupt):
            self.bot.run()
        self.assertTrue(self.bot.stop_event.is_set())

    def test_screenshot_argv_cleanup_success_and_failure(self):
        for failure in (None, "send", "capture", "timeout", "exception"):
            paths = []
            def capture(argv, **kwargs):
                self.assertEqual(argv[0], "scrot")
                self.assertEqual(len(argv), 2)
                self.assertIs(kwargs["shell"], False)
                self.assertEqual(kwargs["timeout"], 15)
                self.assertEqual(kwargs["env"]["DISPLAY"], ":test")
                path = Path(argv[1])
                paths.append(path)
                path.write_bytes(b"mock screenshot")
                if failure == "capture":
                    raise subprocess.CalledProcessError(1, argv)
                if failure == "timeout":
                    raise subprocess.TimeoutExpired(argv, 15)
            def deliver(path, caption):
                self.assertTrue(path.exists())
                self.assertEqual(caption, "🖥 Magicscore computer")
                if failure == "exception":
                    raise RuntimeError("test")
                return failure != "send"
            self.notifier.send_photo.reset_mock()
            self.notifier.send_photo.side_effect = deliver
            with patch.dict(os.environ, {"DISPLAY": ":test", "MAGICSCORE_DISPLAY": ":other"}), patch(CONTROL + "subprocess.run", side_effect=capture):
                if failure == "exception":
                    with self.assertRaises(RuntimeError):
                        send_screen(self.notifier)
                else:
                    send_screen(self.notifier)
            self.assertFalse(paths[0].exists())
            self.assertFalse(paths[0].parent.exists())
            self.assertEqual(self.notifier.send_photo.call_count, 0 if failure in ("capture", "timeout") else 1)

    def test_display_diagnostics_and_fallback(self):
        with patch.dict(os.environ, {}, clear=True), patch(CONTROL + "subprocess.run") as run:
            send_screen(self.notifier)
            run.assert_not_called()
        self.assertIn("DISPLAY", self.notifier.send.call_args.args[0])
        with patch.dict(os.environ, {"MAGICSCORE_DISPLAY": ":1", "MAGICSCORE_XAUTHORITY": "/test/auth"}, clear=True), patch(CONTROL + "subprocess.run", side_effect=FileNotFoundError) as run:
            send_screen(self.notifier)
        self.assertEqual(run.call_args.kwargs["env"]["XAUTHORITY"], "/test/auth")
        self.assertEqual(run.call_args.kwargs["env"]["DISPLAY"], ":1")
        self.assertIn("install scrot", self.notifier.send.call_args.args[0])


    def test_telegram_split_is_lossless_and_non_overlapping(self):
        from data_collector.services.telegram_control import (
            split_telegram_text,
        )

        sentinel = (
            "INTERPRETATION GUARD"
        )

        text = (
            "".join(
                (
                    f"ROW {index:04d} "
                    + ("x" * 73)
                    + "\n"
                )
                for index in range(180)
            )
            + sentinel
            + "\n"
            + "FINAL LINE\n"
        )

        chunks = split_telegram_text(
            text,
            limit=350,
        )

        self.assertGreater(
            len(chunks),
            1,
        )

        self.assertEqual(
            "".join(chunks),
            text,
        )

        self.assertEqual(
            sum(
                chunk.count(sentinel)
                for chunk in chunks
            ),
            1,
        )


    def test_telegram_split_respects_utf16_units(self):
        from data_collector.services.telegram_control import (
            _telegram_utf16_units,
            split_telegram_text,
        )

        text = (
            ("🧠" * 80)
            + "\n"
            + ("⚽ Magicscore\n" * 50)
        )

        chunks = split_telegram_text(
            text,
            limit=37,
        )

        self.assertEqual(
            "".join(chunks),
            text,
        )

        self.assertTrue(
            all(
                _telegram_utf16_units(
                    chunk
                )
                <= 37
                for chunk in chunks
            )
        )


    def test_send_text_chunks_sends_source_exactly_once(self):
        from data_collector.services.telegram_control import (
            send_text_chunks,
        )

        notifier = Mock()
        notifier.send.return_value = True

        text = (
            "".join(
                f"LINE-{index:04d}\n"
                for index in range(500)
            )
            + "UNIQUE-END-MARKER"
        )

        result = send_text_chunks(
            notifier,
            text,
            limit=250,
        )

        self.assertTrue(result)

        delivered = "".join(
            call.args[0]
            for call
            in notifier.send.call_args_list
        )

        self.assertEqual(
            delivered,
            text,
        )

        self.assertEqual(
            delivered.count(
                "UNIQUE-END-MARKER"
            ),
            1,
        )


class TransportTests(SimpleTestCase):
    def test_set_commands_uses_telegram_api(self):
        notifier = TelegramNotifier(token="test", chat_id="202")
        with patch(TRANSPORT + "httpx.post") as post:
            post.return_value.json.return_value = {"ok": True, "result": True}
            notifier.set_commands(CONTROL_COMMANDS)
            notifier.set_commands(CONTROL_COMMANDS, scope={"type": "chat", "chat_id": notifier.chat_id})
            notifier.set_commands(CONTROL_COMMANDS, scope={"type": "chat", "chat_id": notifier.chat_id}, language_code="ru")
            self.assertEqual(post.call_count, 3)
            payloads = [call.kwargs["json"] for call in post.call_args_list]
            for call in post.call_args_list:
                self.assertTrue(call.args[0].endswith("/setMyCommands"))
            self.assertEqual(payloads[0], {"commands": [
                {"command": name, "description": description}
                for name, description in CONTROL_COMMANDS
            ]})
            self.assertEqual([payload["commands"] for payload in payloads], [payloads[0]["commands"]] * 3)
            self.assertEqual(payloads[1]["scope"], {"type": "chat", "chat_id": notifier.chat_id})
            self.assertNotIn("language_code", payloads[1])
            self.assertEqual(payloads[2]["scope"], payloads[1]["scope"])
            self.assertEqual(payloads[2]["language_code"], "ru")

    def test_send_compatible_and_errors_sanitized(self):
        notifier = TelegramNotifier(token="sensitive-token", chat_id="202")
        with patch(TRANSPORT + "httpx.post") as post:
            post.return_value.json.return_value = {"ok": True, "result": {}}
            self.assertTrue(notifier.send("hello"))
            self.assertEqual(post.call_args.kwargs["json"]["text"], "hello")
            post.side_effect = RuntimeError("sensitive-token")
            with self.assertLogs(TRANSPORT.rstrip(".")) as logs:
                self.assertFalse(notifier.send("hello"))
            self.assertNotIn("sensitive-token", str(logs.output))
            with self.assertRaises(TelegramError) as caught:
                notifier.get_updates()
            self.assertNotIn("sensitive-token", str(caught.exception))

    def test_http_client_logs_redact_token(self):
        TelegramNotifier(token="unique-sensitive-token", chat_id="202")
        for name in ("httpx", "httpcore.http11"):
            with self.assertLogs(name, level="DEBUG") as captured:
                logging.getLogger(name).info("HTTP POST %s", "https://api.telegram.org/botunique-sensitive-token/getUpdates")
            self.assertNotIn("unique-sensitive-token", str(captured.output))
            self.assertIn("[REDACTED]", str(captured.output))

    def test_poll_transport_and_photo(self):
        notifier = TelegramNotifier(token="test", chat_id="202")
        with patch(TRANSPORT + "httpx.post") as post:
            post.return_value.json.return_value = {"ok": True, "result": []}
            self.assertEqual(notifier.get_updates(offset=13, timeout=30), [])
            self.assertEqual(post.call_args.kwargs["json"]["offset"], 13)
            self.assertEqual(post.call_args.kwargs["timeout"].connect, 5)
            self.assertEqual(post.call_args.kwargs["timeout"].read, 40)
            with patch("builtins.open") as opened:
                self.assertTrue(notifier.send_photo("test.png", "caption"))
                opened.return_value.__exit__.assert_called_once()
            self.assertIn("files", post.call_args.kwargs)
            post.return_value.json.return_value = {"ok": False}
            self.assertFalse(notifier.send("hello"))

    def test_audit_transport_buttons_callback_and_complete_document(self):
        notifier = TelegramNotifier(token="test", chat_id="202")
        with patch(TRANSPORT + "httpx.post") as post:
            post.return_value.json.return_value = {"ok": True, "result": {}}
            self.assertTrue(notifier.send_buttons("menu", [[{"text": "V091", "callback_data": "audit:v091"}]]))
            self.assertEqual(post.call_args.kwargs["json"]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "audit:v091")
            self.assertTrue(notifier.answer_callback("callback-1"))
            self.assertEqual(post.call_args.kwargs["json"]["callback_query_id"], "callback-1")
            report = "audit\n" * 1000
            self.assertTrue(notifier.send_document("audit.txt", report))
            filename, content, mime_type = post.call_args.kwargs["files"]["document"]
            self.assertEqual(filename, "audit.txt")
            self.assertEqual(content.getvalue(), report.encode("utf-8"))
            self.assertEqual(mime_type, "text/plain; charset=utf-8")


class ReportAndStartupTests(SimpleTestCase):
    def test_menu_registration_precedes_listener_startup(self):
        module = "data_collector.management.commands.telegram_bot."
        for configured_chat_id in ("987654321", "123456789"):
            events = []
            with self.subTest(chat_id=configured_chat_id), patch(module + "TelegramNotifier") as notifier, patch(module + "TelegramControlBot") as bot, patch(module + "signal.signal"):
                notifier.return_value.chat_id = configured_chat_id
                notifier.return_value.set_commands.side_effect = lambda commands, **kwargs: events.append(("menu", commands, kwargs))
                bot.return_value.run.side_effect = lambda: events.append(("run",))
                with self.assertLogs(module.rstrip("."), level="INFO") as logs:
                    call_command("telegram_bot", stdout=io.StringIO())
            scope = {"type": "chat", "chat_id": configured_chat_id}
            self.assertEqual(events, [
                ("menu", CONTROL_COMMANDS, {}),
                ("menu", CONTROL_COMMANDS, {"scope": scope}),
                ("menu", CONTROL_COMMANDS, {"scope": scope, "language_code": "ru"}),
                ("run",),
            ])
            for label in ("default", "admin chat", "admin chat ru"):
                self.assertIn(f"{label} command menu registered", str(logs.output))

    def test_menu_registration_failure_does_not_prevent_polling(self):
        module = "data_collector.management.commands.telegram_bot."
        for failing_call in range(3):
            with self.subTest(failing_call=failing_call), patch(module + "TelegramNotifier") as notifier, patch(module + "TelegramControlBot") as bot, patch(module + "signal.signal"):
                outcomes = [None, None, None]
                outcomes[failing_call] = TelegramError("sensitive-token")
                notifier.return_value.set_commands.side_effect = outcomes
                with self.assertLogs(module.rstrip("."), level="INFO") as logs:
                    call_command("telegram_bot", stdout=io.StringIO())
                bot.return_value.run.assert_called_once_with()
                self.assertEqual(notifier.return_value.set_commands.call_count, 3)
                self.assertIn("command menu registration failed", str(logs.output))
                self.assertNotIn("sensitive-token", str(logs.output))

    def test_daily_command_uses_shared_builder(self):
        module = "data_collector.management.commands.send_api_football_report."
        for state in ("success", "failure"):
            with patch(module + "TelegramNotifier") as notifier, patch(module + "build_api_football_report", return_value="shared") as builder:
                call_command("send_api_football_report", status=state, error="test", stdout=io.StringIO())
                builder.assert_called_once_with(status=state, error="test")
                notifier.return_value.send.assert_called_once_with("shared")

    def test_report_builder_preserves_counters_and_hides_error_text(self):
        with patch.object(reports, "ApiFootballHistoricalCursor") as cursor, patch.object(reports, "ExternalMatchId") as links, patch.object(reports, "RawMatchData") as raw, patch.object(reports, "MatchStatistics") as stats, patch.object(reports, "ApiFootballPredictionSnapshot") as predictions, patch.object(reports, "connection") as connection, patch.object(reports.shutil, "disk_usage") as disk, patch("data_collector.services.odds_diagnostics.odds_metrics", return_value={"total": 10, "available": 7, "availability_pct": 70.0, "live_candidate_unavailable": 2}):
            cursor.objects.get.return_value = SimpleNamespace(start_date=date(2019, 1, 1), end_date=date(2020, 1, 1), next_date="2020-01-01", phase="details", dates_completed=3, fixtures_discovered=4, detailed_fixtures_saved=2, last_error="secret-token")
            links.objects.filter.return_value.count.return_value = 4
            raw.objects.filter.return_value.filter.return_value.count.return_value = 2
            stats.objects.filter.return_value.count.return_value = 2
            stats.objects.filter.return_value.filter.return_value.count.return_value = 1
            predictions.objects.count.return_value = 5
            predictions.objects.filter.return_value.count.return_value = 2
            disk.return_value.free = 10 * 1024**3
            connection.cursor.return_value.__enter__.return_value.fetchone.return_value = [1024**3]
            result = reports.build_api_football_report("failure", "password=secret")
        for text in ("FAILED", "Archive days: 3 / 366", "Odds: 7/10 available (70.0%)", "Odds awaiting retry in 6–30h: 2", "Snapshots: 5", "SSD free: 10.0 GB", "PostgreSQL: 1.00 GB"):
            self.assertIn(text, result)
        self.assertNotIn("secret", result)

    def test_status_success_contains_operational_counters(self):
        with patch.object(reports, "connection") as connection, patch.object(reports, "ApiFootballHistoricalCursor") as cursor:
            connection.cursor.return_value.__enter__.return_value.fetchone.return_value = [1024**3]
            cursor.objects.get.return_value = SimpleNamespace(phase="details", next_date="2020-01-01", dates_completed=3, fixtures_discovered=4, detailed_fixtures_saved=2)
            result = reports.build_status()
        for text in ("Database: OK", "PostgreSQL: 1.00 GB", "Historical phase: details", "Dates completed: 3", "Detailed saved: 2"):
            self.assertIn(text, result)

    def test_status_database_failure_is_safe(self):
        with patch.object(reports, "connection") as connection, patch.object(reports, "ApiFootballHistoricalCursor") as cursor:
            connection.cursor.side_effect = RuntimeError("secret")
            cursor.DoesNotExist = LookupError
            cursor.objects.get.side_effect = LookupError
            result = reports.build_status()
        self.assertIn("Database: unavailable", result)
        self.assertIn("not initialized", result)
        self.assertNotIn("secret", result)

    def test_command_requires_configuration_without_network(self):
        with patch.dict(os.environ, {"TELEGRAM_ALLOWED_USER_IDS": ""}), patch(TRANSPORT + "httpx.post") as post:
            with self.assertRaises(CommandError):
                call_command("telegram_bot", stdout=io.StringIO())
            post.assert_not_called()

    def test_sigterm_sets_stop_and_restores_handler(self):
        module = "data_collector.management.commands.telegram_bot."
        with patch(module + "TelegramNotifier"), patch(module + "signal.signal") as signal_mock, patch(module + "TelegramControlBot") as bot:
            def run():
                signal_mock.call_args_list[0].args[1](signal.SIGTERM, None)
                self.assertTrue(bot.call_args.kwargs["stop_event"].is_set())
            bot.return_value.run.side_effect = run
            call_command("telegram_bot", stdout=io.StringIO())
            self.assertEqual(signal_mock.call_count, 2)
