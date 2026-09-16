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
