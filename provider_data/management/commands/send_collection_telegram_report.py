"""Send the prior completed UTC-day provider report to TECH Telegram once.

One service run at 09:00 Europe/Kyiv. --dry-run never sends nor writes.
"""
import fcntl
import json
import os
from datetime import date, datetime, timedelta, timezone as UTC
from pathlib import Path
import tempfile

from django.core.management.base import BaseCommand, CommandError
from data_collector.notifications.telegram import TelegramNotifier
from provider_data.services.collection_daily_report import build_report


class Command(BaseCommand):
    help = "Daily read-only provider data report for the existing technical Telegram bot."

    def add_arguments(self, parser):
        parser.add_argument("--date", help="Completed UTC date YYYY-MM-DD")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **opts):
        utc_day = datetime.now(UTC.utc).date()
        try:
            day = date.fromisoformat(opts["date"]) if opts["date"] else utc_day - timedelta(days=1)
        except ValueError as exc:
            raise CommandError("Invalid UTC report date") from exc
        if day >= utc_day:
            raise CommandError("Only completed UTC days can be reported")
        root = Path(os.environ.get("MAGICSCORE_COLLECTOR_ROOT",
                                   "/data/projects/football_predictor"))
        ledger_path = Path(os.environ.get(
            "API_FOOTBALL_QUOTA_LEDGER",
            str(root / "logs/api_football_quota.json"),
        ))
        state_dir = root / "logs/magicscore_provider_daily_reports"
        day_file = state_dir / (day.isoformat() + ".json")
        if opts["dry_run"]:
            text, _ = build_report(
                day, ledger_path=ledger_path, root=root, state_dir=state_dir,
            )
            self.stdout.write("REPORT PREVIEW: HTTP_TO_PROVIDERS=0 TELEGRAM=0 WRITES=0")
            self.stdout.write(text)
            return

        bot = TelegramNotifier()  # TECH TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID only
        if not bot.enabled:
            raise CommandError("Technical Telegram bot/chat is not configured")
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if state_dir.is_symlink():
            raise CommandError("Unsafe report state directory")
        lock_file = state_dir / ".report.lock"
        with lock_file.open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if day_file.exists():
                self.stdout.write(f"REPORT ALREADY SENT: {day}")
                return
            text, cursors, summary = build_report(
                day, ledger_path=ledger_path, root=root, state_dir=state_dir,
                include_summary=True,
            )
            if not bot.send(text):
                raise CommandError("Technical Telegram delivery failed; will retry")
            content = {
                "day": day.isoformat(),
                "sent_at_utc": datetime.now(UTC.utc).isoformat(),
                "cursors": cursors,
                "summary": summary,
            }
            fd, name = tempfile.mkstemp(prefix=".report-", dir=state_dir)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as output:
                    json.dump(content, output, sort_keys=True)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(name, day_file)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
            self.stdout.write(f"TECH TELEGRAM DAILY REPORT SENT: {day}")
