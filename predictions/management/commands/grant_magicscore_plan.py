from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from predictions.models import MagicscoreTelegramSubscriber


VALID_PLANS = {
    MagicscoreTelegramSubscriber.Plan.FREE,
    MagicscoreTelegramSubscriber.Plan.PLUS,
    MagicscoreTelegramSubscriber.Plan.PRO,
}


class Command(BaseCommand):
    help = "Manually grant a Magicscore plan to a Telegram subscriber."

    def add_arguments(self, parser):
        parser.add_argument(
            "telegram_user_id",
            type=int,
            help="Telegram user ID of the subscriber.",
        )
        parser.add_argument(
            "plan",
            choices=sorted(VALID_PLANS),
            help="Plan to grant: free, plus or pro.",
        )
        parser.add_argument(
            "--days",
            type=int,
            default=None,
            help=(
                "Number of days until expiration. "
                "Omit for non-expiring manual access."
            ),
        )
        parser.add_argument(
            "--reason",
            default="manual",
            choices=[
                "manual",
                "tester",
                "promo",
                "partner",
                "gift",
            ],
            help="Administrative reason for the grant.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would change without saving.",
        )

    def handle(self, *args, **options):
        telegram_user_id = options["telegram_user_id"]
        plan = options["plan"]
        days = options["days"]
        reason = options["reason"]
        dry_run = options["dry_run"]

        try:
            subscriber = MagicscoreTelegramSubscriber.objects.get(
                telegram_user_id=telegram_user_id
            )
        except MagicscoreTelegramSubscriber.DoesNotExist:
            raise CommandError(
                f"Subscriber with Telegram user ID "
                f"{telegram_user_id} not found."
            )

        if days is not None and days <= 0:
            raise CommandError("--days must be greater than zero.")

        if plan == MagicscoreTelegramSubscriber.Plan.FREE:
            if days is not None:
                raise CommandError(
                    "--days cannot be used when setting FREE."
                )

            expires_at = None

        elif days is None:
            expires_at = None

        else:
            expires_at = timezone.now() + timedelta(days=days)

        old_plan = subscriber.plan
        old_expires = subscriber.plan_expires_at

        self.stdout.write(
            f"Subscriber: "
            f"{subscriber.username or subscriber.first_name or '-'}"
        )
        self.stdout.write(
            f"Telegram user ID: {subscriber.telegram_user_id}"
        )
        self.stdout.write(
            f"Old plan: {old_plan}"
        )
        self.stdout.write(
            f"Old expiration: {old_expires}"
        )
        self.stdout.write(
            f"New plan: {plan}"
        )
        self.stdout.write(
            f"New expiration: {expires_at}"
        )
        self.stdout.write(
            f"Reason: {reason}"
        )

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    "DRY RUN: database was not changed."
                )
            )
            return

        subscriber.plan = plan
        subscriber.plan_expires_at = expires_at

        subscriber.save(
            update_fields=[
                "plan",
                "plan_expires_at",
                "last_seen_at",
            ]
        )

        self.stdout.write(
            self.style.SUCCESS(
                f"Plan successfully changed to {plan.upper()}."
            )
        )
