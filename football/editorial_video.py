"""Factual video story contract; rendering lives in editorial_premium.

The original 13-second eSpeak slideshow renderer was retired after visual review.
"""

from dataclasses import dataclass


class EditorialMediaError(Exception):
    pass


@dataclass(frozen=True)
class VideoScene:
    eyebrow: str
    headline: str
    detail: str
    speech: str
    probability: float | None = None


@dataclass(frozen=True)
class VideoStory:
    platform: str
    slot: str
    topic: str
    match_id: int
    tournament_id: int
    tournament: str
    home_team: str
    away_team: str
    kickoff_utc: str
    provenance: dict
    scenes: tuple[VideoScene, ...]


def render_story(*args, **kwargs):
    raise EditorialMediaError(
        "Deprecated 13-second eSpeak slideshow renderer is disabled. "
        "Use football.editorial_premium.render_premium_story."
    )
