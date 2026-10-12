from django.conf import settings
from django import template


register = template.Library()


@register.filter
def percentage(value, digits=1):
    if value is None:
        return "—"

    try:
        digits = int(digits)
        return f"{float(value) * 100:.{digits}f}%"
    except (TypeError, ValueError):
        return "—"


@register.filter
def outcome_ru(value):
    """
    Converts outcome labels to Russian betting notation:
    H/HOME/1 -> П1
    D/DRAW/X -> X
    A/AWAY/2 -> П2
    """
    if value is None:
        return ""

    raw = str(value).strip().upper()

    mapping = {
        "1": "П1",
        "H": "П1",
        "HOME": "П1",

        "X": "X",
        "D": "X",
        "DRAW": "X",

        "2": "П2",
        "A": "П2",
        "AWAY": "П2",
    }
    return mapping.get(raw, str(value))


@register.simple_tag
def magicscore_static_version():
    return getattr(settings, "MAGICSCORE_STATIC_VERSION", "1")




@register.filter
def percentage0(value):
    """Render probability as a whole percentage."""
    if value is None:
        return "—"

    try:
        return f"{float(value) * 100:.0f}%"
    except (TypeError, ValueError):
        return "—"


@register.filter
def probability_band(value):
    """CSS size class for labels inside narrow probability segments."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return "tiny"

    if value < 0.14:
        return "tiny"

    if value < 0.22:
        return "compact"

    return "full"
