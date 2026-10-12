"""Controlled lazy registry for built-in content formats."""

from content_engine.formats.base import ContentFormatDefinition


class ContentFormatRegistryError(Exception):
    pass


class DuplicateContentFormat(ContentFormatRegistryError):
    pass


class UnsupportedContentFormat(ContentFormatRegistryError):
    pass


_REGISTRY = {}
_BUILTINS_LOADED = False


def register_content_format(definition):
    if not isinstance(definition, ContentFormatDefinition):
        raise TypeError("definition must be a ContentFormatDefinition.")
    if definition.content_type in _REGISTRY:
        raise DuplicateContentFormat(
            f"Content format {definition.content_type!r} is already registered."
        )
    _REGISTRY[definition.content_type] = definition
    return definition


def _load_builtins():
    global _BUILTINS_LOADED
    if _BUILTINS_LOADED:
        return
    from content_engine.formats.match_preview import DEFINITION as match_preview
    from content_engine.formats.post_match_review import DEFINITION as post_match_review
    from content_engine.formats.prediction_of_day import DEFINITION as prediction_of_day
    from content_engine.formats.stat_battle import DEFINITION as stat_battle
    from content_engine.formats.weekend_radar import DEFINITION as weekend_radar
    from content_engine.formats.round_in_60 import DEFINITION as round_in_60

    for definition in (
        prediction_of_day,
        match_preview,
        stat_battle,
        post_match_review,
        weekend_radar,
        round_in_60,
    ):
        register_content_format(definition)
    _BUILTINS_LOADED = True


def get_content_format(content_type):
    _load_builtins()
    try:
        return _REGISTRY[content_type]
    except (KeyError, TypeError) as exc:
        raise UnsupportedContentFormat(
            f"Unsupported content format: {content_type!r}."
        ) from exc


def registered_content_formats():
    _load_builtins()
    return tuple(_REGISTRY)
