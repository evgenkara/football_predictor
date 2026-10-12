"""Language selection for localized Product API v1 display fields."""

from functools import wraps

from django.conf import settings
from django.utils.translation import get_language, override
from django.utils.translation.trans_real import parse_accept_lang_header


SUPPORTED_API_LANGUAGES = frozenset({"ru", "en", "uk"})
DEFAULT_API_LANGUAGE = "ru"


def _supported_language(value):
    if not value:
        return None

    normalized = str(value).strip().replace("_", "-").split("-", 1)[0].lower()
    return normalized if normalized in SUPPORTED_API_LANGUAGES else None


def resolve_api_language(request):
    """Resolve ``lang``, Accept-Language, Django language, then Russian."""

    query_params = getattr(request, "query_params", request.GET)
    explicit = _supported_language(query_params.get("lang"))
    if explicit:
        return explicit

    accept_language = request.headers.get("Accept-Language", "")
    for language, quality in parse_accept_lang_header(accept_language):
        if quality == 0:
            continue
        supported = _supported_language(language)
        if supported:
            return supported

    return (
        _supported_language(get_language())
        or _supported_language(settings.LANGUAGE_CODE)
        or DEFAULT_API_LANGUAGE
    )


def localized_api_view(view):
    """Run serialization with the Product API request language activated."""

    @wraps(view)
    def wrapped(request, *args, **kwargs):
        with override(resolve_api_language(request)):
            return view(request, *args, **kwargs)

    return wrapped
