"""Authorized, fixed-command Telegram control loop. No Telegram text is executable."""
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from io import StringIO
from pathlib import Path

from django.core.management import call_command
from django.db import close_old_connections
from django.utils import timezone

from data_collector.services.telegram_reports import (
    build_api_football_report,
    build_prediction_performance_report,
    build_status,
)
from predictions.services import telegram_analytics
from data_collector.services.magicscore_strategy_audits import AUDITS, run_audit
from data_collector.services.express_v11_telegram import format_report
from predictions.services.model_arena.express_router_v11 import REPORT_JSON as EXPRESS_V11_REPORT_JSON

logger = logging.getLogger(__name__)
CONTROL_COMMANDS = (
    ("help", "Справка по командам"),
    ("status", "Состояние Magicscore"),
    ("screen", "Скриншот рабочего стола"),
    ("report", "Общий отчёт системы"),
    ("arena", "Model Arena prospective"),
    ("m17", "M17-v3 Predictability"),
    ("markets", "OU25/BTTS Predictability"),
    ("express", "Express v1.1 prospective"),
    ("stats", "Статистика Telegram"),
    ("growth", "Рост подписчиков"),
    ("plans", "Тарифы подписчиков"),
    ("activity", "Активность пользователей"),
    ("funnel", "Воронка пользователей"),
    ("sources", "Источники пользователей"),
    ("audit", "Меню аудитов"),
    ("audit_v091", "Аудит V091"),
    ("audit_express", "Аудит Express Shadow"),
    ("audit_goal_market", "Аудит Goal Market"),
    ("audit_telegram", "Аудит отправленных прогнозов"),
    ("audit_all", "Запустить все аудиты"),
)
HELP = "\n".join((
    "⚽ Magicscore Remote Control",
    "",
    *(f"/{command} — {description}" for command, description in CONTROL_COMMANDS),
    "/predictions — Статистика прогнозов",
))

AUDIT_COMMANDS = {
    "/audit_v091": "v091", "/audit_express": "express",
    "/audit_goal_market": "goal_market", "/audit_telegram": "telegram",
    "/audit_all": "all",
}
AUDIT_BUTTONS = [
    [{"text": "📊 V091", "callback_data": "audit:v091"}],
    [{"text": "🧩 Express Shadow", "callback_data": "audit:express"}],
    [{"text": "⚽ Goal Market", "callback_data": "audit:goal_market"}],
    [{"text": "📤 Telegram Sent", "callback_data": "audit:telegram"}],
    [{"text": "🔎 Run All", "callback_data": "audit:all"}],
]
AUDIT_ORDER = ("v091", "express", "goal_market", "telegram")
AUDIT_FILE_LABELS = {
    "v091": "v091", "express": "express_shadow",
    "goal_market": "goal_market", "telegram": "telegram_sent",
}


def build_model_arena_report():
    """Run the fixed read-only Arena management command in-process."""
    output = StringIO()
    call_command(
        "report_magicscore_arena",
        stdout=output,
        stderr=output,
        verbosity=0,
    )
    text = output.getvalue().strip()
    return text or "Model Arena report completed with no output."


def build_m17_v3_report():
    """Run the frozen M17-v3 prospective shadow report in-process."""
    output = StringIO()
    call_command(
        "report_magicscore_m17_v3_shadow",
        stdout=output,
        stderr=output,
        verbosity=0,
    )
    text = output.getvalue().strip()
    return text or "M17-v3 report completed with no output."


def build_markets_report():
    """
    Read-only prospective market pipeline:

    Candidate Matrix Predictability
        -> Pairwise v2
        -> Value Router v1
    """
    commands = (
        "report_magicscore_candidate_matrix_predictability",
        "report_magicscore_unified_market_pairwise_v2",
        "report_magicscore_value_router_v1",
        "report_magicscore_express_router_v1",
        "report_magicscore_express_router_v11",
    )

    sections = []

    for command in commands:
        output = StringIO()

        call_command(
            command,
            stdout=output,
            stderr=output,
            verbosity=0,
        )

        text = output.getvalue().strip()

        if not text:
            text = (
                f"{command} completed "
                "with no output."
            )

        sections.append(text)

    return (
        "\n\n"
        + ("=" * 72)
        + "\n\n"
    ).join(sections)

def build_express_v11_report():
    """Recompute frozen v1.1 research report, then format its verified JSON."""
    call_command(
        "report_magicscore_express_router_v11",
        stdout=StringIO(), stderr=StringIO(), verbosity=0,
    )
    payload = json.loads(EXPRESS_V11_REPORT_JSON.read_text(encoding="utf-8"))
    return format_report(payload)


def _telegram_units(text):
    """Telegram counts message length in UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def _telegram_utf16_units(text):
    """Telegram counts message length in UTF-16 code units."""
    return len(
        text.encode("utf-16-le")
    ) // 2


def _telegram_prefix(text, limit):
    """
    Return the longest prefix whose UTF-16 size
    does not exceed limit, plus the remainder.
    """
    if limit < 2:
        raise ValueError(
            "Telegram chunk limit must be at least 2"
        )

    units = 0
    end = 0

    for index, char in enumerate(text):
        char_units = (
            2
            if ord(char) > 0xFFFF
            else 1
        )

        if units + char_units > limit:
            break

        units += char_units
        end = index + 1

    return (
        text[:end],
        text[end:],
    )


def split_telegram_text(text, limit=3500):
    """
    Split Telegram text without overlap or loss.

    Invariants:
    - ''.join(chunks) == original text
    - every source character appears exactly once
    - every chunk stays within the UTF-16 limit
    - line boundaries are preferred where possible
    """

    if not isinstance(limit, int) or limit < 2:
        raise ValueError(
            "Telegram chunk limit must be an integer >= 2"
        )

    if text is None:
        text = ""

    if not isinstance(text, str):
        text = str(text)

    if text == "":
        return [""]

    chunks = []

    current_parts = []
    current_units = 0


    def flush():
        nonlocal current_parts
        nonlocal current_units

        if current_parts:
            chunks.append(
                "".join(current_parts)
            )

            current_parts = []
            current_units = 0


    for line in text.splitlines(
        keepends=True
    ):

        remaining = line

        # A single very long line may itself
        # exceed Telegram's limit.
        while (
            _telegram_utf16_units(
                remaining
            )
            > limit
        ):
            flush()

            piece, remaining = (
                _telegram_prefix(
                    remaining,
                    limit,
                )
            )

            if not piece:
                raise ValueError(
                    "Unable to split Telegram text"
                )

            chunks.append(piece)

        remaining_units = (
            _telegram_utf16_units(
                remaining
            )
        )

        if (
            current_parts
            and (
                current_units
                + remaining_units
                > limit
            )
        ):
            flush()

        current_parts.append(
            remaining
        )

        current_units += (
            remaining_units
        )


    flush()

    # Defensive invariants. These operate only on
    # local text and never mutate/send anything.
    if "".join(chunks) != text:
        raise RuntimeError(
            "Telegram splitter lost or duplicated text"
        )

    if any(
        _telegram_utf16_units(chunk)
        > limit
        for chunk in chunks
    ):
        raise RuntimeError(
            "Telegram splitter exceeded message limit"
        )

    return chunks or [""]


def send_text_chunks(notifier, text, limit=3500):
    """Deliver a long fixed report as sequential Telegram messages."""
    for chunk in split_telegram_text(text, limit=limit):
        if not notifier.send(chunk):
            return False
    return True


def send_screen(notifier):
    env = os.environ.copy()
    for name in ("DISPLAY", "XAUTHORITY"):
        if not env.get(name) and env.get(f"MAGICSCORE_{name}"):
            env[name] = env[f"MAGICSCORE_{name}"]
    if not env.get("DISPLAY"):
        notifier.send("Screenshot unavailable: configure DISPLAY for the desktop session.")
        return
    try:
        # Private directory and unique pathname; cleanup includes capture/send failures.
        with tempfile.TemporaryDirectory(prefix="magicscore-screen-") as directory:
            path = Path(directory) / "screen.png"
            subprocess.run(
                ["scrot", str(path)], shell=False, check=True, timeout=15,
                env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            if not notifier.send_photo(path, caption="🖥 Magicscore computer"):
                notifier.send("Screenshot delivery failed. Please try again later.")
    except FileNotFoundError:
        notifier.send("Screenshot unavailable: install scrot on the host.")
    except subprocess.TimeoutExpired:
        notifier.send("Screenshot capture timed out.")
    except (OSError, subprocess.CalledProcessError):
        notifier.send("Screenshot unavailable: check the desktop session, DISPLAY and XAUTHORITY.")


class TelegramControlBot:
    def __init__(self, notifier, stop_event=None):
        self.notifier = notifier
        self.stop_event = stop_event if stop_event is not None else threading.Event()
        self.offset = None
        self.started = time.monotonic()
        self.audit_running = set()
        self.audit_recent = {}

    def handle_update(self, update):
        if not isinstance(update, dict):
            return
        if isinstance(update.get("callback_query"), dict):
            self.handle_callback(update["callback_query"])
            return
        message = update.get("message")
        if not isinstance(message, dict):
            return
        sender, chat = message.get("from"), message.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return
        if not self.notifier.is_authorized(sender.get("id"), chat.get("id")):
            return
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return
        command = text.split()[0]
        # Deliberately accept only exact commands, with no shell/argument syntax.
        if command == "/help":
            self.notifier.send(HELP)
        elif command == "/screen":
            send_screen(self.notifier)
        elif command == "/status":
            self.notifier.send(build_status() + f"\nBot uptime: {int(time.monotonic() - self.started)} s")
        elif command == "/report":
            self.notifier.send(
                build_api_football_report()
            )
            self.notifier.send(
                build_prediction_performance_report()
            )
        elif command == "/arena":
            report = build_model_arena_report()
            if not send_text_chunks(self.notifier, report):
                self.notifier.send(
                    "Model Arena delivery failed. Please try again later."
                )

        elif command == "/m17":
            report = build_m17_v3_report()
            if not send_text_chunks(self.notifier, report):
                self.notifier.send(
                    "M17-v3 report delivery failed. Please try again later."
                )

        elif command == "/markets":
            report = build_markets_report()
            if not send_text_chunks(self.notifier, report):
                self.notifier.send(
                    "Markets report delivery failed. Please try again later."
                )


        elif command == "/express":
            report = build_express_v11_report()
            if not send_text_chunks(self.notifier, report):
                self.notifier.send(
                    "Express v1.1 delivery failed. Please try again later."
                )

        elif command == "/predictions":
            self.notifier.send(
                build_prediction_performance_report()
            )
        elif command in {"/stats", "/growth", "/plans", "/activity", "/funnel", "/sources"}:
            self.notifier.send(getattr(telegram_analytics, command[1:])())
        elif command == "/audit":
            self.notifier.send_buttons("STRATEGY AUDITS\n\nChoose report:", AUDIT_BUTTONS)
        elif command in AUDIT_COMMANDS:
            self.run_requested_audit(sender["id"], AUDIT_COMMANDS[command])
        elif command.startswith("/"):
            self.notifier.send("Unknown command. Use /help.")

    def handle_callback(self, callback):
        sender = callback.get("from")
        message = callback.get("message")
        chat = message.get("chat") if isinstance(message, dict) else None
        if not isinstance(sender, dict) or not isinstance(chat, dict):
            return
        user_id = sender.get("id")
        if not self.notifier.is_authorized(user_id, chat.get("id")):
            return
        data = callback.get("data")
        if not isinstance(data, str) or not data.startswith("audit:"):
            return
        key = data[6:]
        if key not in AUDITS and key != "all":
            return
        callback_id = callback.get("id")
        if isinstance(callback_id, str) and callback_id:
            self.notifier.answer_callback(callback_id)
        self.run_requested_audit(user_id, key)

    def run_requested_audit(self, user_id, key):
        run_key = (user_id, key)
        now = time.monotonic()
        if run_key in self.audit_running or now - self.audit_recent.get(run_key, -1000) < 10:
            self.notifier.send("Audit already running or just completed. Please wait a moment.")
            return
        self.audit_running.add(run_key)
        try:
            if key == "all":
                for index, audit_key in enumerate(AUDIT_ORDER, 1):
                    self.notifier.send(f"⏳ AUDIT {index}/4 — {AUDITS[audit_key][0]}")
                    self._run_one(audit_key)
            else:
                self.notifier.send(f"⏳ Running {AUDITS[key][0]} audit…")
                self._run_one(key)
        finally:
            self.audit_running.discard(run_key)
            self.audit_recent[run_key] = time.monotonic()

    def _run_one(self, key):
        label = AUDITS[key][0]
        try:
            output = run_audit(key)
            if not output:
                output = "Report completed with no output."
            if len(output.encode("utf-16-le")) // 2 <= 3500:
                delivered = self.notifier.send(output)
            else:
                day = timezone.localdate().isoformat()
                filename = f"magicscore_{AUDIT_FILE_LABELS[key]}_audit_{day}.txt"
                delivered = self.notifier.send_document(filename, output, caption=f"{label} full audit")
            if not delivered:
                raise RuntimeError("Audit delivery failed")
            self.notifier.send(f"✅ {label} completed")
        except Exception:
            logger.exception("Magicscore %s audit failed", key)
            self.notifier.send(f"❌ {label} failed; see server logs.")

    def poll_once(self):
        updates = self.notifier.get_updates(offset=self.offset, timeout=30)
        for update in updates:
            if self.stop_event.is_set():
                break
            if not isinstance(update, dict):
                continue
            update_id = update.get("update_id")
            if type(update_id) is not int or update_id < 0:
                continue
            if self.offset is not None and update_id < self.offset:
                continue
            # Advance even on malformed messages/command errors: no poison-update loop.
            self.offset = update_id + 1
            try:
                close_old_connections()
                self.handle_update(update)
            except Exception:
                logger.exception("Telegram command failed")
                message = update.get("message") or (update.get("callback_query") or {}).get("message")
                if isinstance(message, dict):
                    sender, chat = message.get("from"), message.get("chat")
                    if isinstance(sender, dict) and isinstance(chat, dict) and self.notifier.is_authorized(
                        sender.get("id"), chat.get("id")
                    ):
                        self.notifier.send("Command unavailable. Please try again later.")
            finally:
                close_old_connections()

    def run(self):
        try:
            while not self.stop_event.is_set():
                try:
                    self.poll_once()
                except Exception:
                    logger.warning("Telegram polling failed; retrying in 5 seconds")
                    self.stop_event.wait(5)
                else:
                    # Also bound CPU/request rate if Telegram returns immediately.
                    self.stop_event.wait(0.5)
        except KeyboardInterrupt:
            self.stop_event.set()
