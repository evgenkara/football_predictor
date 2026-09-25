"""Measured layouts and deterministic pagination for Round Results carousels."""

from content_engine.graphics.carousel.layout import CarouselSlideLayout, _fitted
from content_engine.graphics.carousel.models import (
    CarouselSlideRole,
    RoundResultsCarouselContent,
)
from content_engine.graphics.layout import GraphicCrestElement
from content_engine.rendering.layout import FontBook


MAX_RESULT_ROWS_PER_SLIDE = 5


def paginate_results(result_matches, rows_per_slide=MAX_RESULT_ROWS_PER_SLIDE):
    """Return stable, non-empty pages without dropping or duplicating results."""

    results = tuple(result_matches)
    if not results:
        raise ValueError("At least one persisted round result is required.")
    if (
        isinstance(rows_per_slide, bool)
        or not isinstance(rows_per_slide, int)
        or not 1 <= rows_per_slide <= MAX_RESULT_ROWS_PER_SLIDE
    ):
        raise ValueError(
            f"rows_per_slide must be between 1 and {MAX_RESULT_ROWS_PER_SLIDE}."
        )
    return tuple(
        results[index : index + rows_per_slide]
        for index in range(0, len(results), rows_per_slide)
    )


def terminal_counts_text(facts):
    parts = []
    for count, label in (
        (facts.postponed_count, "POSTPONED"),
        (facts.cancelled_count, "CANCELLED"),
        (facts.abandoned_count, "ABANDONED"),
        (facts.awarded_count, "AWARDED"),
        (facts.walkover_count, "WALKOVER"),
    ):
        if count:
            parts.append(f"{count} {label}")
    return "  •  ".join(parts)


def build_round_cover_layout(content, profile, draw, *, fonts=None):
    if not isinstance(content, RoundResultsCarouselContent):
        raise TypeError("content must be RoundResultsCarouselContent.")
    if profile.role != CarouselSlideRole.COVER:
        raise TypeError("profile must be the Round Results cover profile.")
    book = fonts or FontBook()
    visual = profile.visual
    facts = content.facts
    elements = [
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", "ROUND RECAP", profile.bounds("eyebrow"),
                visual.primary, max_size=46, min_size=32),
        _fitted(draw, book, "competition", facts.tournament.upper(),
                profile.bounds("competition"), visual.text_primary,
                max_size=58, min_size=30, max_lines=2, spacing=6),
        _fitted(draw, book, "round", f"ROUND {facts.round_number}",
                profile.bounds("round"), visual.secondary, max_size=100, min_size=64),
        _fitted(draw, book, "goals", f"{facts.total_goals}\nGOALS",
                profile.bounds("goals"), visual.text_primary,
                max_size=76, min_size=48, max_lines=2, spacing=4),
        _fitted(draw, book, "results", f"{facts.result_match_count}\nRESULTS",
                profile.bounds("results"), visual.text_primary,
                max_size=76, min_size=48, max_lines=2, spacing=4),
        _fitted(draw, book, "swipe", "SWIPE  →", profile.bounds("swipe"),
                visual.secondary, max_size=48, min_size=34),
    ]
    status = terminal_counts_text(facts)
    if status:
        elements.append(
            _fitted(draw, book, "status", status, profile.bounds("status"),
                    visual.text_secondary, max_size=34, min_size=22)
        )
    return CarouselSlideLayout(
        profile, 0, CarouselSlideRole.COVER, tuple(elements)
    )


def build_round_summary_layout(content, position, profile, draw, *, fonts=None):
    if not isinstance(content, RoundResultsCarouselContent):
        raise TypeError("content must be RoundResultsCarouselContent.")
    if profile.role != CarouselSlideRole.SUMMARY:
        raise TypeError("profile must be the Round Results summary profile.")
    book = fonts or FontBook()
    visual = profile.visual
    facts = content.facts
    values = (
        ("brand", "MAGICSCORE", "brand", visual.text_primary, 44, 34, "left"),
        ("eyebrow", "ROUND SUMMARY", "eyebrow", visual.primary, 44, 30, "center"),
        ("context", f"{facts.tournament.upper()}  •  ROUND {facts.round_number}",
         "context", visual.text_secondary, 28, 18, "center"),
        ("total_label", "TOTAL GOALS", "total_label", visual.text_secondary, 30, 22, "center"),
        ("total_value", str(facts.total_goals), "total_value", visual.secondary, 112, 72, "center"),
        ("home_label", "HOME WINS", "home_label", visual.text_secondary, 27, 18, "center"),
        ("home_value", str(facts.home_wins), "home_value", visual.text_primary, 82, 54, "center"),
        ("draw_label", "DRAWS", "draw_label", visual.text_secondary, 27, 18, "center"),
        ("draw_value", str(facts.draws), "draw_value", visual.text_primary, 82, 54, "center"),
        ("away_label", "AWAY WINS", "away_label", visual.text_secondary, 27, 18, "center"),
        ("away_value", str(facts.away_wins), "away_value", visual.text_primary, 82, 54, "center"),
        ("clean_label", "CLEAN-SHEET WINS", "clean_label", visual.text_secondary, 28, 19, "center"),
        ("clean_value", str(facts.clean_sheet_wins), "clean_value", visual.primary, 78, 52, "center"),
    )
    elements = [
        _fitted(draw, book, key, text, profile.bounds(bounds_key), color,
                max_size=max_size, min_size=min_size, align=align)
        for key, text, bounds_key, color, max_size, min_size, align in values
    ]
    status = terminal_counts_text(facts)
    if status:
        elements.append(
            _fitted(draw, book, "status", status, profile.bounds("status"),
                    visual.negative, max_size=30, min_size=20)
        )
    return CarouselSlideLayout(
        profile, position, CarouselSlideRole.SUMMARY, tuple(elements)
    )


def build_result_board_layout(
    content, results, position, page_number, page_count, profile, draw, *, fonts=None
):
    if not isinstance(content, RoundResultsCarouselContent):
        raise TypeError("content must be RoundResultsCarouselContent.")
    if profile.role != CarouselSlideRole.RESULT_BOARD:
        raise TypeError("profile must be the Round Results board profile.")
    results = tuple(results)
    if not 1 <= len(results) <= MAX_RESULT_ROWS_PER_SLIDE:
        raise ValueError("A result board requires one to five persisted results.")
    book = fonts or FontBook()
    visual = profile.visual
    facts = content.facts
    elements = [
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", f"ROUND {facts.round_number} RESULTS",
                profile.bounds("eyebrow"), visual.primary,
                max_size=42, min_size=28, align="left"),
        _fitted(draw, book, "page", f"{page_number}/{page_count}",
                profile.bounds("page"), visual.text_secondary,
                max_size=26, min_size=18, align="right"),
    ]
    crests = []
    for row, result in enumerate(results):
        elements.extend(
            (
                _fitted(draw, book, f"home_team_{row}", result.home_team.upper(),
                        profile.bounds(f"home_team_{row}"), visual.text_primary,
                        max_size=27, min_size=17, max_lines=2, spacing=3, align="right"),
                _fitted(draw, book, f"home_score_{row}", str(result.home_score),
                        profile.bounds(f"home_score_{row}"), visual.secondary,
                        max_size=58, min_size=38),
                _fitted(draw, book, f"dash_{row}", "—", profile.bounds(f"dash_{row}"),
                        visual.text_secondary, max_size=38, min_size=28),
                _fitted(draw, book, f"away_score_{row}", str(result.away_score),
                        profile.bounds(f"away_score_{row}"), visual.secondary,
                        max_size=58, min_size=38),
                _fitted(draw, book, f"away_team_{row}", result.away_team.upper(),
                        profile.bounds(f"away_team_{row}"), visual.text_primary,
                        max_size=27, min_size=17, max_lines=2, spacing=3, align="left"),
            )
        )
        crests.extend(
            (
                GraphicCrestElement(f"home_crest_{row}", profile.bounds(f"home_crest_{row}")),
                GraphicCrestElement(f"away_crest_{row}", profile.bounds(f"away_crest_{row}")),
            )
        )
    return CarouselSlideLayout(
        profile=profile,
        position=position,
        role=CarouselSlideRole.RESULT_BOARD,
        text_elements=tuple(elements),
        crest_elements=tuple(crests),
        match_ids=tuple(result.match_id for result in results),
    )


def governed_highlights(facts):
    highlights = []
    if facts.biggest_winning_margin is not None:
        highlights.append(("BIGGEST WINNING MARGIN", facts.biggest_winning_margin))
    highlights.append(("HIGHEST-SCORING MATCH", facts.highest_scoring_match))
    return tuple(highlights)


def build_highlights_layout(content, position, profile, draw, *, fonts=None):
    if not isinstance(content, RoundResultsCarouselContent):
        raise TypeError("content must be RoundResultsCarouselContent.")
    if profile.role != CarouselSlideRole.HIGHLIGHTS:
        raise TypeError("profile must be the Round Results highlights profile.")
    book = fonts or FontBook()
    visual = profile.visual
    highlights = governed_highlights(content.facts)
    elements = [
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", "ROUND HIGHLIGHTS", profile.bounds("eyebrow"),
                visual.primary, max_size=44, min_size=30),
        _fitted(draw, book, "footer", "FACTS FROM THE FINAL SCORES",
                profile.bounds("footer"), visual.text_secondary,
                max_size=28, min_size=20),
    ]
    crests = []
    for index, (label, result) in enumerate(highlights):
        elements.extend(
            (
                _fitted(draw, book, f"label_{index}", label,
                        profile.bounds(f"label_{index}"), visual.secondary,
                        max_size=31, min_size=21),
                _fitted(draw, book, f"home_team_{index}", result.home_team.upper(),
                        profile.bounds(f"home_team_{index}"), visual.text_primary,
                        max_size=27, min_size=17, max_lines=2, spacing=3),
                _fitted(draw, book, f"score_{index}",
                        f"{result.home_score}  —  {result.away_score}",
                        profile.bounds(f"score_{index}"), visual.text_primary,
                        max_size=62, min_size=42),
                _fitted(draw, book, f"away_team_{index}", result.away_team.upper(),
                        profile.bounds(f"away_team_{index}"), visual.text_primary,
                        max_size=27, min_size=17, max_lines=2, spacing=3),
            )
        )
        crests.extend(
            (
                GraphicCrestElement(f"home_crest_{index}", profile.bounds(f"home_crest_{index}")),
                GraphicCrestElement(f"away_crest_{index}", profile.bounds(f"away_crest_{index}")),
            )
        )
    match_ids = tuple(dict.fromkeys(result.match_id for _label, result in highlights))
    return CarouselSlideLayout(
        profile=profile,
        position=position,
        role=CarouselSlideRole.HIGHLIGHTS,
        text_elements=tuple(elements),
        crest_elements=tuple(crests),
        match_ids=match_ids,
    )


def build_round_cta_layout(content, position, profile, draw, *, fonts=None):
    if not isinstance(content, RoundResultsCarouselContent):
        raise TypeError("content must be RoundResultsCarouselContent.")
    if profile.role != CarouselSlideRole.CTA:
        raise TypeError("profile must be the Round Results CTA profile.")
    book = fonts or FontBook()
    visual = profile.visual
    elements = (
        _fitted(draw, book, "brand", "MAGICSCORE", profile.bounds("brand"),
                visual.text_primary, max_size=44, min_size=34, align="left"),
        _fitted(draw, book, "eyebrow", "ROUND RECAP", profile.bounds("eyebrow"),
                visual.primary, max_size=40, min_size=28),
        _fitted(draw, book, "headline", "FULL MATCH DATA\nAND ANALYSIS",
                profile.bounds("headline"), visual.text_primary,
                max_size=74, min_size=50, max_lines=2, spacing=12),
        _fitted(draw, book, "cta", content.cta, profile.bounds("cta"),
                visual.secondary, max_size=42, min_size=25,
                max_lines=3, spacing=8),
        _fitted(draw, book, "close", "MAGICSCORE", profile.bounds("close"),
                visual.text_primary, max_size=54, min_size=38),
    )
    return CarouselSlideLayout(profile, position, CarouselSlideRole.CTA, elements)
