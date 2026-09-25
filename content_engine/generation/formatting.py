"""Locale-independent formatting for FC-003 English templates."""

from datetime import timezone
from decimal import Decimal, ROUND_HALF_UP

from content_engine.generation.models import GeneratedContentValidationError


MONTH_NAMES = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)


def format_probability(probability):
    """Format a stored decimal as a whole percent without changing the payload value."""

    percent = (Decimal(str(probability)) * Decimal("100")).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_UP,
    )
    return f"{percent}%"


def format_kickoff_iso(kickoff_at):
    if kickoff_at.tzinfo is None or kickoff_at.utcoffset() is None:
        raise GeneratedContentValidationError("Canonical kickoff must be timezone-aware.")
    return kickoff_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def format_kickoff_spoken(kickoff_at):
    kickoff_utc = kickoff_at.astimezone(timezone.utc)
    return (
        f"{MONTH_NAMES[kickoff_utc.month]} {kickoff_utc.day} "
        f"at {kickoff_utc:%H:%M} UTC"
    )
