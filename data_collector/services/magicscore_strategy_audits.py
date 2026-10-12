"""Fixed, read-only entry points for existing strategy reports."""

from io import StringIO

from django.core.management import call_command

from predictions.services.telegram_delivery_audit import build_telegram_sent_audit


AUDITS = {
    "v091": ("V091", "report_magicscore_v091"),
    "express": ("EXPRESS SHADOW", "report_magicscore_express_shadow"),
    "goal_market": ("GOAL MARKET", "report_magicscore_goal_market_v1"),
    "telegram": ("TELEGRAM SENT", None),
}


def run_audit(key):
    """Use only the four reviewed read-only reports, with no Telegram arguments."""
    if key not in AUDITS:
        raise ValueError("Unknown audit")
    command = AUDITS[key][1]
    if command is None:
        return build_telegram_sent_audit()
    output = StringIO()
    call_command(command, stdout=output)
    return output.getvalue().strip()
