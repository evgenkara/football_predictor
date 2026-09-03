import re


_ROUND_PATTERNS = (
    re.compile(r"Regular Season - (?P<number>[1-9][0-9]*)"),
    re.compile(r"Round (?P<number>[1-9][0-9]*)"),
)

_MAX_POSITIVE_INTEGER = 2_147_483_647


def normalize_round_number(label: object) -> int | None:
    """Return a canonical ordinary round number for an accepted full label."""

    if not isinstance(label, str):
        return None

    for pattern in _ROUND_PATTERNS:
        match = pattern.fullmatch(label)

        if match is None:
            continue

        number_text = match.group("number")

        if len(number_text) > 10:
            return None

        try:
            number = int(number_text)
        except (TypeError, ValueError):
            return None

        if 0 < number <= _MAX_POSITIVE_INTEGER:
            return number

        return None

    return None
