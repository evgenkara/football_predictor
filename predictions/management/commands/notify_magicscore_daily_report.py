import os
from datetime import date

from django.core.management.base import (
    BaseCommand,
)
from django.utils import timezone

from data_collector.notifications.telegram import (
    TelegramNotifier,
)

from predictions.management.commands.notify_magicscore_telegram import (
    lang_for,
    send_message,
)

from predictions.models import (
    MagicscoreTelegramDailyReportDelivery,
    MagicscoreTelegramSubscriber,
)

from predictions.services.telegram_daily_report import (
    build_report,
    due_report_date,
    render_report,
)


class Command(BaseCommand):

    help = (
        "Send the daily all-Official-Picks "
        "Telegram report."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

        parser.add_argument(
            "--date",
            help="YYYY-MM-DD report date",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        dry_run = options[
            "dry_run"
        ]

        explicit_date = options.get(
            "date"
        )

        if explicit_date:
            report_date = date.fromisoformat(
                explicit_date
            )
        else:
            report_date = due_report_date()

        if report_date is None:
            self.stdout.write(
                "Daily report is not due yet."
            )
            return

        data = build_report(
            report_date
        )

        if not data["ready"]:
            self.stdout.write(
                "Daily report waiting for settlements: "
                f"date={report_date} "
                f"total={data['total']} "
                f"pending={data['pending']}"
            )
            return

        subscribers = list(
            MagicscoreTelegramSubscriber.objects
            .filter(
                is_active=True
            )
            .order_by("id")
        )

        self.stdout.write(
            f"report_date={report_date} "
            f"official_picks={data['total']} "
            f"subscribers={len(subscribers)} "
            f"dry_run={dry_run}"
        )

        token = os.getenv(
            "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN"
        )

        if not dry_run and not token:
            raise SystemExit(
                "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN "
                "is not configured"
            )

        sent = 0
        skipped = 0

        for subscriber in subscribers:

            delivery, _ = (
                MagicscoreTelegramDailyReportDelivery
                .objects
                .get_or_create(
                    subscriber=subscriber,
                    report_date=report_date,
                )
            )

            if (
                delivery.sent_at
                is not None
                and not dry_run
            ):
                skipped += 1
                continue

            lang = lang_for(
                subscriber
            )

            message = render_report(
                data,
                lang,
            )

            if dry_run:
                self.stdout.write(
                    ""
                )
                self.stdout.write(
                    "----- "
                    f"subscriber={subscriber.pk} "
                    f"plan={subscriber.plan} "
                    f"lang={lang} -----"
                )
                self.stdout.write(
                    message
                )
                continue

            bot = TelegramNotifier(
                token=token,
                chat_id=str(
                    subscriber.chat_id
                ),
            )

            send_message(
                bot,
                subscriber.chat_id,
                message,
            )

            delivery.sent_at = (
                timezone.now()
            )

            delivery.save(
                update_fields=[
                    "sent_at",
                ]
            )

            sent += 1

        self.stdout.write(
            f"sent={sent} "
            f"already_sent={skipped}"
        )
