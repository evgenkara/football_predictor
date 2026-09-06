"""Pure publication metadata constraints shared with the typed YouTube request."""


def valid_youtube_title(value):
    if not isinstance(value, str):
        return False
    try:
        return (bool(value.strip()) and len(value) <= 100
                and len(value.encode("utf-8")) <= 400
                and not any(c in value for c in "<>\r\n")
                and not any(ord(c) < 32 and c != "\t" for c in value))
    except UnicodeError:
        return False
