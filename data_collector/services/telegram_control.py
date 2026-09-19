"""Authorized, fixed-command Telegram control loop. No Telegram text is executable."""
import logging
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from django.db import close_old_connections

from data_collector.services.telegram_reports import (
    build_api_football_report,
    build_prediction_performance_report,
    build_status,
)
from predictions.services import telegram_analytics

logger = logging.getLogger(__name__)
HELP = """⚽ Magicscore Remote Control

/screen — screenshot
/status — system status
/report — полный отчет
/predictions — статистика прогнозов
/stats — product overview
/growth — acquisition
/plans — customer plans
/activity — active users
/funnel — conversion events
/sources — acquisition sources
/help — commands"""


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

    def handle_update(self, update):
        if not isinstance(update, dict):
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

        elif command == "/predictions":
            self.notifier.send(
                build_prediction_performance_report()
            )
        elif command in {"/stats", "/growth", "/plans", "/activity", "/funnel", "/sources"}:
            self.notifier.send(getattr(telegram_analytics, command[1:])())
        elif command.startswith("/"):
            self.notifier.send("Unknown command. Use /help.")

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
                logger.warning("Telegram command failed; details withheld")
                message = update.get("message")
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
