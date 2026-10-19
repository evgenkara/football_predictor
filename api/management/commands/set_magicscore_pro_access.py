"""Manual PRO grants require explicit privileged server CLI, never HTTP."""
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models.functions import Lower, Trim
from django.utils import timezone

from api.models import ProductAccount


class Command(BaseCommand):
    help = "Safely grant/revoke PRO for one exact verified superuser identity."

    def add_arguments(self, parser):
        parser.add_argument("--username", required=True)
        parser.add_argument("--email", required=True)
        operation = parser.add_mutually_exclusive_group(required=True)
        operation.add_argument("--grant", action="store_true")
        operation.add_argument("--revoke", action="store_true")
        parser.add_argument(
            "--apply", action="store_true",
            help="Commit the change; without this option the command is dry-run.",
        )

    @transaction.atomic
    def handle(self, *args, **options):
        user_model = get_user_model()
        username = options["username"].strip()
        email = options["email"].strip().lower()
        if not username or not email or "@" not in email:
            raise CommandError("Exact username and normalized email are required")
        try:
            user = user_model._default_manager.select_for_update().get(
                username=username,
            )
        except user_model.DoesNotExist as error:
            raise CommandError("Target user not found") from error
        if user.email.strip().lower() != email:
            raise CommandError("STOP: username/email do not identify the same account")
        if not user.is_active or not user.is_superuser:
            raise CommandError("STOP: only an active verified Django superuser can be granted manual PRO")
        # Legacy duplicate emails should be resolved by an administrator, not
        # silently linked or granted across multiple identities.
        matches = user_model._default_manager.alias(
            normalized_email=Lower(Trim("email")),
        ).filter(normalized_email=email)
        if matches.count() != 1:
            raise CommandError("STOP: ambiguous email across existing accounts")
        action = "REVOKE" if options["revoke"] else "GRANT"
        if not options["apply"]:
            account = ProductAccount.objects.filter(user=user).first()
            state = bool(account and account.manual_pro_granted_at)
            self.stdout.write(
                f"DRY RUN: {action} PRO; username={username}; "
                f"user_id={user.pk}; currently_granted={state}; DB_WRITES=0"
            )
            return
        account, _ = ProductAccount.objects.select_for_update().get_or_create(
            user=user,
        )
        account.manual_pro_granted_at = (
            None if options["revoke"] else timezone.now()
        )
        account.save(update_fields=["manual_pro_granted_at", "updated_at"])
        self.stdout.write(
            self.style.SUCCESS(
                f"{action} COMPLETE: user_id={user.pk}; "
                f"active={account.manual_pro_granted_at is not None}"
            )
        )
