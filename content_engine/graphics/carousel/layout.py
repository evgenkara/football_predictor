"""Measured static layouts for Weekend Radar carousel slide roles."""

from dataclasses import dataclass

from PIL import ImageDraw

from content_engine.generation.formatting import format_probability
from content_engine.graphics.carousel.models import (
    CarouselSlideRole,
    WeekendRadarCarouselContent,
)
from content_engine.graphics.carousel.presentation import CarouselPresentationProfile
from content_engine.graphics.layout import (
    GraphicCrestElement,
    GraphicLayoutError,
    GraphicTextElement,
)
from content_engine.rendering.layout import FontBook, fit_text


@dataclass(frozen=True, slots=True)
class CarouselSlideLayout:
    profile: CarouselPresentationProfile
    position: int
    role: CarouselSlideRole
    text_elements: tuple[GraphicTextElement, ...]
    crest_elements: tuple[GraphicCrestElement, ...] = ()
    rank: int | None = None
    match_id: int | None = None
    match_ids: tuple[int, ...] = ()

    def text(self, key):
        for element in self.text_elements:
            if element.key == key:
                return element.text
        raise KeyError(key)

    def bounds(self):
        return (("logo", self.profile.bounds("logo")),) + tuple(
            (element.key, element.bounds)
            for element in (*self.text_elements, *self.crest_elements)
        )


def _fitted(
    draw,
    fonts,
    key,
    text,
    bounds,
    color,
    *,
    max_size,
    min_size,
    max_lines=1,
    spacing=8,
    align="center",
):
    try:
        fitted = fit_text(
            draw,
            text,
            bounds,
            max_size=max_size,
            min_size=min_size,
            max_lines=max_lines,
            spacing=spacing,
            font_loader=fonts.load,
        )
    except ValueError as exc:
        raise GraphicLayoutError(
            f"Carousel {key} cannot fit within its documented bounds."
        ) from exc
    return GraphicTextElement(key, text, fitted, color, align, spacing)


def build_cover_layout(content, profile, draw, *, fonts=None):
    if not isinstance(content, WeekendRadarCarouselContent):
        raise TypeError("content must be WeekendRadarCarouselContent.")
    if profile.role != CarouselSlideRole.COVER:
        raise TypeError("profile must be the Weekend Radar cover profile.")
    book = fonts or FontBook()
    visual = profile.visual
    count = len(content.matches)
    elements = (
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", "WEEKEND RADAR", profile.bounds("eyebrow"),
                visual.primary, max_size=48, min_size=34),
        _fitted(draw, book, "count", f"{count} MATCHES", profile.bounds("count"),
                visual.text_primary, max_size=132, min_size=82),
        _fitted(draw, book, "title", "TO WATCH", profile.bounds("title"),
                visual.secondary, max_size=94, min_size=62),
        _fitted(draw, book, "context", "THIS WEEKEND", profile.bounds("context"),
                visual.text_secondary, max_size=38, min_size=28),
        _fitted(draw, book, "swipe", "SWIPE  →", profile.bounds("swipe"),
                visual.accent, max_size=50, min_size=34),
    )
    return CarouselSlideLayout(profile, 0, CarouselSlideRole.COVER, elements)


def build_match_layout(content, fixture, position, profile, draw, *, fonts=None):
    if not isinstance(content, WeekendRadarCarouselContent):
        raise TypeError("content must be WeekendRadarCarouselContent.")
    expected_role = (
        CarouselSlideRole.TOP_FIXTURE if fixture.rank == 1 else CarouselSlideRole.MATCH
    )
    if profile.role != expected_role:
        raise TypeError("Match slide profile does not match its persisted rank.")
    book = fonts or FontBook()
    visual = profile.visual
    elements = [
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "rank", f"#{fixture.rank}", profile.bounds("rank"),
                visual.primary, max_size=104 if fixture.rank == 1 else 90,
                min_size=68, align="left"),
        _fitted(draw, book, "competition", fixture.tournament.upper(),
                profile.bounds("competition"), visual.text_primary,
                max_size=30, min_size=18, align="center"),
        _fitted(draw, book, "kickoff", fixture.kickoff_display.upper(),
                profile.bounds("kickoff"), visual.text_secondary,
                max_size=25, min_size=17),
        _fitted(draw, book, "home_team", fixture.home_team.upper(),
                profile.bounds("home_team"), visual.text_primary,
                max_size=36, min_size=24, max_lines=2, spacing=5),
        _fitted(draw, book, "away_team", fixture.away_team.upper(),
                profile.bounds("away_team"), visual.text_primary,
                max_size=36, min_size=24, max_lines=2, spacing=5),
        _fitted(draw, book, "versus", "VS", profile.bounds("versus"),
                visual.accent, max_size=44, min_size=32),
        _fitted(draw, book, "footer", "MAGICSCORE • WEEKEND RADAR",
                profile.bounds("footer"), visual.text_secondary,
                max_size=24, min_size=18),
    ]
    if fixture.rank == 1:
        elements.append(
            _fitted(draw, book, "top_fixture", "TOP FIXTURE",
                    profile.bounds("top_fixture"), visual.accent,
                    max_size=36, min_size=26, align="right")
        )
    if fixture.signal_label is not None:
        elements.extend(
            (
                _fitted(draw, book, "signal_heading", "MAGICSCORE SIGNAL",
                        profile.bounds("signal_heading"), visual.primary,
                        max_size=23, min_size=17),
                _fitted(draw, book, "signal", fixture.signal_label.upper(),
                        profile.bounds("signal"), visual.text_primary,
                        max_size=43, min_size=23, max_lines=2, spacing=5),
                _fitted(draw, book, "probability",
                        format_probability(fixture.signal_probability),
                        profile.bounds("probability"), visual.accent,
                        max_size=54, min_size=38),
            )
        )
    return CarouselSlideLayout(
        profile=profile,
        position=position,
        role=expected_role,
        text_elements=tuple(elements),
        crest_elements=(
            GraphicCrestElement("home_crest", profile.bounds("home_crest")),
            GraphicCrestElement("away_crest", profile.bounds("away_crest")),
        ),
        rank=fixture.rank,
        match_id=fixture.match_id,
        match_ids=(fixture.match_id,),
    )


def build_cta_layout(content, position, profile, draw, *, fonts=None):
    if not isinstance(content, WeekendRadarCarouselContent):
        raise TypeError("content must be WeekendRadarCarouselContent.")
    if profile.role != CarouselSlideRole.CTA:
        raise TypeError("profile must be the Weekend Radar CTA profile.")
    book = fonts or FontBook()
    visual = profile.visual
    elements = (
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", "WEEKEND RADAR", profile.bounds("eyebrow"),
                visual.primary, max_size=38, min_size=28),
        _fitted(draw, book, "headline", "FULL MATCH ANALYSIS\nIN MAGICSCORE",
                profile.bounds("headline"), visual.text_primary,
                max_size=76, min_size=54, max_lines=2, spacing=14),
        _fitted(draw, book, "cta", content.cta, profile.bounds("cta"),
                visual.secondary, max_size=43, min_size=26,
                max_lines=3, spacing=8),
        _fitted(draw, book, "close", "YOUR WEEKEND STARTS HERE",
                profile.bounds("close"), visual.accent,
                max_size=42, min_size=28),
    )
    return CarouselSlideLayout(profile, position, CarouselSlideRole.CTA, elements)
