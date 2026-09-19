"""Shared historical result-send boundary for delivery and read-only audits."""
from datetime import datetime

# Non-Official customer deliveries before the qualified feed rollout are
# intentionally not retried by the notifier.
TELEGRAM_QUALIFIED_FEED_STARTED_AT = datetime.fromisoformat(
    "2026-09-18T06:35:40+00:00"
)


def current_result_policy_cutoff():
    """The notifier owns eligibility; older notifier versions have no cutoff."""
    from predictions.management.commands import notify_magicscore_telegram
    return getattr(notify_magicscore_telegram, "TELEGRAM_QUALIFIED_FEED_STARTED_AT", None)
