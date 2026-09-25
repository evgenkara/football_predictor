"""Atomic deterministic renderer for registered ordered PNG carousels."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
from types import MappingProxyType

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from PIL import Image, ImageDraw

from content_engine.assets.models import RenderAssetBundle
from content_engine.assets.resolver import MissingTeamCrest, resolve_team_crest_set
from content_engine.graphics.carousel.layout import (
    CarouselSlideLayout,
    build_cover_layout,
    build_cta_layout,
    build_match_layout,
)
from content_engine.graphics.carousel.models import (
    CarouselRenderResult,
    CarouselSlideResult,
    CarouselSlideRole,
    CarouselSurface,
)
from content_engine.graphics.carousel.presentation import (
    CAROUSEL_PRESENTATION_PROFILES,
    get_carousel_presentation_profile,
)
from content_engine.graphics.carousel.validation import (
    CarouselInputError,
    validate_round_results_carousel,
    validate_weekend_radar_carousel,
)
from content_engine.graphics.carousel.round_layout import (
    build_highlights_layout,
    build_result_board_layout,
    build_round_cover_layout,
    build_round_cta_layout,
    build_round_summary_layout,
    governed_highlights,
    paginate_results,
)
from content_engine.graphics.carousel.round_presentation import (
    ROUND_RESULTS_PRESENTATION_PROFILES,
    get_round_results_profile,
)
from content_engine.graphics.layout import GraphicLayoutError
from content_engine.graphics.renderer import (
    _draw_crest,
    _draw_text,
    _mix,
    _png_bytes,
    _safe_component,
)
from content_engine.models import (
    CarouselRender,
    CarouselSlideMatchProvenance,
    CarouselSlideRender,
    ContentItem,
)
from content_engine.rendering.layout import Bounds, FontBook
from content_engine.rendering.presentation import RenderPresentationContext


RENDERER_NAME = "magicscore_carousel"
RENDERER_VERSION = "gc005.v1"
CAROUSEL_ARTIFACT_ROOT = PurePosixPath("artifacts/content/graphics/carousels")
GRAPHIC_ARTIFACT_ROOT = PurePosixPath("artifacts/content/graphics")
MANIFEST_VERSION = "carousel.v1"


class CarouselRenderError(Exception):
    """A controlled ordered-carousel render failure."""


@dataclass(frozen=True, slots=True)
class _PreparedSlide:
    layout: CarouselSlideLayout
    logical_path: PurePosixPath
    value: bytes
    sha256: str


def _background(profile):
    visual = profile.visual
    width, height = profile.spec.width, profile.spec.height
    image = Image.new("RGB", (width, height), visual.background)
    draw = ImageDraw.Draw(image)
    for index in range(90):
        ratio = index / 89
        color = _mix(visual.background, visual.background_secondary, ratio)
        top = round(index * height / 90)
        bottom = round((index + 1) * height / 90)
        draw.rectangle((0, top, width, bottom), fill=color)
    grid = _mix(visual.line, visual.background, 0.48)
    for x in range(-height, width + height, 116):
        draw.line((x, 0, x + height, height), fill=grid, width=1)
    for y in range(0, height, 112):
        draw.line((0, y, width, y), fill=grid, width=1)
    glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse((-340, -260, 610, 690), fill=(*visual.primary, 22))
    glow_draw.ellipse((650, 820, 1390, 1510), fill=(*visual.accent, 18))
    return Image.alpha_composite(image.convert("RGBA"), glow).convert("RGB")


def _brand_mark(draw, bounds, visual):
    radius = bounds.width // 2
    x = bounds.left + radius
    y = bounds.top + bounds.height // 2
    draw.ellipse(
        (x - radius, y - radius, x + radius, y + radius),
        outline=visual.primary,
        width=4,
    )
    draw.line(
        (x - 10, y + 5, x, y - 9, x + 10, y + 5),
        fill=visual.primary,
        width=4,
        joint="curve",
    )


def _draw_layout_text(draw, layout, fonts):
    for element in layout.text_elements:
        _draw_text(draw, element, fonts)
    _brand_mark(draw, layout.profile.bounds("logo"), layout.profile.visual)


def compose_weekend_radar_cover(content, profile):
    image = _background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_cover_layout(content, profile, draw, fonts=fonts)
    visual = profile.visual
    safe = profile.spec.safe_bounds

    pitch = Bounds(116, 914, 964, 1094)
    draw.rounded_rectangle(
        (pitch.left, pitch.top, pitch.right, pitch.bottom),
        radius=28,
        outline=_mix(visual.primary, visual.background, 0.35),
        width=3,
    )
    centre_x = profile.spec.width // 2
    centre_y = (pitch.top + pitch.bottom) // 2
    draw.line((centre_x, pitch.top, centre_x, pitch.bottom), fill=visual.line, width=2)
    draw.ellipse(
        (centre_x - 58, centre_y - 58, centre_x + 58, centre_y + 58),
        outline=visual.line,
        width=2,
    )
    draw.line((safe.left, 184, safe.right, 184), fill=visual.line, width=2)
    draw.line((safe.left, 184, safe.left + 220, 184), fill=visual.accent, width=7)
    draw.rounded_rectangle((72, 316, 84, 770), radius=6, fill=visual.accent)
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_weekend_radar_match(content, fixture, position, profile, assets):
    if not isinstance(assets, RenderAssetBundle):
        raise TypeError("assets must be a RenderAssetBundle.")
    image = _background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_match_layout(content, fixture, position, profile, draw, fonts=fonts)
    visual = profile.visual
    safe = profile.spec.safe_bounds

    emphasis = {5: 2, 4: 2, 3: 4, 2: 6, 1: 8}[fixture.rank]
    accent = visual.primary if fixture.rank in {5, 4, 3, 1} else visual.accent
    draw.line((safe.left, 142, safe.right, 142), fill=visual.line, width=2)
    draw.line((safe.left, 142, safe.left + 150 + (6 - fixture.rank) * 46, 142),
              fill=accent, width=emphasis)

    fixture_top = min(profile.bounds("home_crest").top, profile.bounds("away_crest").top) - 24
    fixture_bottom = max(profile.bounds("home_team").bottom, profile.bounds("away_team").bottom) + 18
    draw.rounded_rectangle(
        (safe.left + 8, fixture_top, safe.right - 8, fixture_bottom),
        radius=46 if fixture.rank == 1 else 36,
        fill=_mix(visual.surface, visual.background, 0.14),
        outline=accent if fixture.rank <= 2 else visual.line,
        width=4 if fixture.rank == 1 else 2,
    )
    centre_x = profile.spec.width // 2
    centre_y = (profile.bounds("versus").top + profile.bounds("versus").bottom) // 2
    ring = 84 if fixture.rank == 1 else 72
    draw.ellipse(
        (centre_x - ring, centre_y - ring, centre_x + ring, centre_y + ring),
        outline=_mix(accent, visual.surface, 0.35),
        width=3,
    )
    draw.line(
        (centre_x, fixture_top + 30, centre_x, fixture_bottom - 30),
        fill=_mix(visual.line, visual.surface, 0.28),
        width=2,
    )

    if fixture.signal_label is not None:
        panel = Bounds(
            profile.bounds("signal_heading").left - 30,
            profile.bounds("signal_heading").top - 24,
            profile.bounds("signal_heading").right + 30,
            profile.bounds("probability").bottom + 20,
        )
        draw.rounded_rectangle(
            (panel.left, panel.top, panel.right, panel.bottom),
            radius=32,
            fill=_mix(visual.surface_alt, visual.background, 0.12),
            outline=accent,
            width=3,
        )
        draw.rounded_rectangle(
            (panel.left + 34, panel.top, panel.right - 34, panel.top + 8),
            radius=4,
            fill=accent,
        )

    _draw_crest(image, assets.home_crest, profile.bounds("home_crest"), visual=visual)
    _draw_crest(image, assets.away_crest, profile.bounds("away_crest"), visual=visual)
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_weekend_radar_cta(content, position, profile):
    image = _background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_cta_layout(content, position, profile, draw, fonts=fonts)
    visual = profile.visual
    safe = profile.spec.safe_bounds

    draw.line((safe.left, 184, safe.right, 184), fill=visual.line, width=2)
    draw.line((safe.left, 184, safe.right - 320, 184), fill=visual.primary, width=7)
    draw.rounded_rectangle(
        (92, 358, 988, 948),
        radius=52,
        fill=_mix(visual.surface, visual.background, 0.10),
        outline=visual.primary,
        width=3,
    )
    centre_x = profile.spec.width // 2
    draw.ellipse((centre_x - 92, 972, centre_x + 92, 1156),
                 outline=_mix(visual.accent, visual.background, 0.20), width=5)
    draw.line((centre_x - 34, 1074, centre_x, 1030, centre_x + 34, 1074),
              fill=visual.accent, width=8, joint="curve")
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def _round_background(profile):
    visual = profile.visual
    width, height = profile.spec.width, profile.spec.height
    image = Image.new("RGB", (width, height), visual.background)
    draw = ImageDraw.Draw(image)
    for index in range(75):
        ratio = index / 74
        color = _mix(visual.background, visual.background_secondary, ratio * 0.7)
        top = round(index * height / 75)
        bottom = round((index + 1) * height / 75)
        draw.rectangle((0, top, width, bottom), fill=color)
    for y in range(170, height, 94):
        draw.line((0, y, width, y), fill=_mix(visual.line, visual.background, 0.35), width=1)
    draw.rectangle((0, 0, 18, height), fill=visual.primary)
    draw.rectangle((18, 0, 24, height), fill=visual.secondary)
    return image


def _round_header(draw, layout):
    visual = layout.profile.visual
    safe = layout.profile.spec.safe_bounds
    draw.line((safe.left, 148, safe.right, 148), fill=visual.line, width=2)
    draw.line((safe.left, 148, safe.left + 260, 148), fill=visual.primary, width=7)


def _draw_scoreboard_crest(image, crest, bounds, *, visual):
    """Compose approved crests legibly inside compact broadcast-scoreboard slots."""

    draw = ImageDraw.Draw(image)
    panel = Bounds(bounds.left + 3, bounds.top + 3, bounds.right - 3, bounds.bottom - 3)
    draw.ellipse(
        (panel.left + 5, panel.top + 8, panel.right + 5, panel.bottom + 8),
        fill=_mix(visual.shadow, visual.background, 0.20),
    )
    draw.ellipse(
        (panel.left, panel.top, panel.right, panel.bottom),
        fill=visual.surface, outline=visual.line, width=3,
    )
    with Image.open(crest.path) as source:
        source.load()
        rgba = source.convert("RGBA")
    maximum = (max(1, panel.width - 22), max(1, panel.height - 22))
    rgba.thumbnail(maximum, Image.Resampling.LANCZOS)
    left = panel.left + (panel.width - rgba.width) // 2
    top = panel.top + (panel.height - rgba.height) // 2
    image.paste(rgba, (left, top), rgba)


def compose_round_results_cover(content, profile):
    image = _round_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_round_cover_layout(content, profile, draw, fonts=fonts)
    visual = profile.visual
    _round_header(draw, layout)
    draw.rounded_rectangle(
        (72, 300, 1008, 602), radius=30,
        fill=_mix(visual.surface, visual.background, 0.10),
        outline=visual.primary, width=3,
    )
    for left, right in ((92, 520), (560, 988)):
        draw.rounded_rectangle(
            (left, 642, right, 840), radius=24,
            fill=visual.surface, outline=visual.line, width=2,
        )
    draw.line((540, 676, 540, 808), fill=visual.secondary, width=3)
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_round_results_summary(content, position, profile):
    image = _round_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_round_summary_layout(content, position, profile, draw, fonts=fonts)
    visual = profile.visual
    _round_header(draw, layout)
    draw.rounded_rectangle(
        (92, 330, 988, 586), radius=30,
        fill=visual.surface, outline=visual.secondary, width=3,
    )
    for left, right in ((72, 386), (386, 694), (694, 1008)):
        draw.rounded_rectangle(
            (left + 10, 624, right - 10, 846), radius=24,
            fill=_mix(visual.surface_alt, visual.background, 0.08),
            outline=visual.line, width=2,
        )
    draw.rounded_rectangle(
        (92, 910, 988, 1136), radius=24,
        fill=visual.surface, outline=visual.primary, width=3,
    )
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_round_results_board(
    content, results, position, page_number, page_count, profile, crest_map
):
    image = _round_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_result_board_layout(
        content, results, position, page_number, page_count, profile, draw, fonts=fonts
    )
    visual = profile.visual
    _round_header(draw, layout)
    for row, result in enumerate(results):
        top = 268 + row * 188
        bottom = top + 142
        draw.rounded_rectangle(
            (72, top, 1008, bottom), radius=20,
            fill=visual.surface if row % 2 == 0 else visual.surface_alt,
            outline=visual.line, width=2,
        )
        draw.rectangle((506, top + 14, 574, bottom - 14), fill=visual.background)
        _draw_scoreboard_crest(
            image, crest_map[result.home_team_id],
            profile.bounds(f"home_crest_{row}"), visual=visual,
        )
        _draw_scoreboard_crest(
            image, crest_map[result.away_team_id],
            profile.bounds(f"away_crest_{row}"), visual=visual,
        )
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_round_results_highlights(content, position, profile, crest_map):
    image = _round_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_highlights_layout(content, position, profile, draw, fonts=fonts)
    visual = profile.visual
    _round_header(draw, layout)
    for index, (_label, result) in enumerate(governed_highlights(content.facts)):
        top = 286 + index * 436
        bottom = top + 390
        draw.rounded_rectangle(
            (84, top, 996, bottom), radius=28,
            fill=visual.surface, outline=visual.secondary if index == 0 else visual.primary,
            width=3,
        )
        _draw_scoreboard_crest(
            image, crest_map[result.home_team_id],
            profile.bounds(f"home_crest_{index}"), visual=visual,
        )
        _draw_scoreboard_crest(
            image, crest_map[result.away_team_id],
            profile.bounds(f"away_crest_{index}"), visual=visual,
        )
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def compose_round_results_cta(content, position, profile):
    image = _round_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_round_cta_layout(content, position, profile, draw, fonts=fonts)
    visual = profile.visual
    _round_header(draw, layout)
    draw.rounded_rectangle(
        (92, 382, 988, 930), radius=42,
        fill=visual.surface, outline=visual.primary, width=3,
    )
    draw.rectangle((92, 382, 988, 394), fill=visual.secondary)
    draw.ellipse((460, 948, 620, 1108), outline=visual.primary, width=5)
    draw.line((500, 1038, 540, 996, 580, 1038),
              fill=visual.secondary, width=8, joint="curve")
    _draw_layout_text(draw, layout, fonts)
    return image, layout


def _logical_directory(content_key, identity, requested):
    if requested is None:
        return CAROUSEL_ARTIFACT_ROOT / (
            f"{_safe_component(content_key)}--{identity[:20]}"
        )
    try:
        path = PurePosixPath(requested)
    except TypeError as exc:
        raise CarouselRenderError(
            "artifact_directory must be a relative logical directory."
        ) from exc
    raw = str(requested)
    if (
        path.is_absolute()
        or raw.startswith(("~", "\\"))
        or "\\" in raw
        or ":" in raw
        or ".." in path.parts
        or path.parts[:3] != GRAPHIC_ARTIFACT_ROOT.parts
        or len(path.parts) < 4
        or path.suffix
    ):
        raise CarouselRenderError(
            "artifact_directory must be a safe directory below "
            "artifacts/content/graphics/."
        )
    return path


def _weekend_provenance(content):
    return [
        {
            "position": fixture.rank - 1,
            "rank": fixture.rank,
            "match_id": fixture.match_id,
            "prediction_snapshot_id": fixture.prediction_snapshot_id,
        }
        for fixture in content.matches
    ]


def _round_provenance(content):
    return [
        {
            "position": result.position,
            "match_id": result.match_id,
            "prediction_snapshot_id": None,
        }
        for result in content.matches
    ]


def _team_ids(content):
    return tuple(
        team_id
        for item in content.matches
        for team_id in (item.home_team_id, item.away_team_id)
    )


@dataclass(frozen=True, slots=True)
class CarouselFormatAdapter:
    content_type: str
    validator: object
    profiles: object
    provenance: object
    prepare_slides: object
    include_match_ids: bool = False


def _render_identity(content_item, content, crest_map, adapter):
    identity = {
        "assets": [
            [team_id, crest_map[team_id].sha256]
            for team_id in sorted(crest_map)
        ],
        "content_item_id": content_item.pk,
        "content_key": content.content_key,
        "payload": content_item.structured_payload,
        "payload_version": content_item.payload_version,
        "profiles": [
            [role.value, profile.key, profile.central_hierarchy]
            for role, profile in adapter.profiles.items()
        ],
        "provenance": adapter.provenance(content),
        "renderer_name": RENDERER_NAME,
        "renderer_version": RENDERER_VERSION,
        "surface": CarouselSurface.POST.value,
    }
    serialized = json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _prepare_weekend_slides(content, logical_directory, crest_map):
    prepared = []
    cover_profile = get_carousel_presentation_profile(CarouselSlideRole.COVER)
    image, layout = compose_weekend_radar_cover(content, cover_profile)
    value = _png_bytes(image, expected_size=(1080, 1350))
    prepared.append(
        _PreparedSlide(
            layout,
            logical_directory / "00-cover.png",
            value,
            hashlib.sha256(value).hexdigest(),
        )
    )

    for position, fixture in enumerate(reversed(content.matches), start=1):
        role = (
            CarouselSlideRole.TOP_FIXTURE
            if fixture.rank == 1
            else CarouselSlideRole.MATCH
        )
        profile = get_carousel_presentation_profile(role)
        assets = RenderAssetBundle(
            crest_map[fixture.home_team_id],
            crest_map[fixture.away_team_id],
        )
        image, layout = compose_weekend_radar_match(
            content, fixture, position, profile, assets
        )
        value = _png_bytes(image, expected_size=(1080, 1350))
        prepared.append(
            _PreparedSlide(
                layout,
                logical_directory / f"{position:02d}-rank-{fixture.rank}.png",
                value,
                hashlib.sha256(value).hexdigest(),
            )
        )

    position = len(content.matches) + 1
    cta_profile = get_carousel_presentation_profile(CarouselSlideRole.CTA)
    image, layout = compose_weekend_radar_cta(content, position, cta_profile)
    value = _png_bytes(image, expected_size=(1080, 1350))
    prepared.append(
        _PreparedSlide(
            layout,
            logical_directory / f"{position:02d}-cta.png",
            value,
            hashlib.sha256(value).hexdigest(),
        )
    )
    return tuple(prepared)


def _prepared(layout, logical_path, image):
    value = _png_bytes(image, expected_size=(1080, 1350))
    return _PreparedSlide(
        layout, logical_path, value, hashlib.sha256(value).hexdigest()
    )


def _prepare_round_results_slides(content, logical_directory, crest_map):
    prepared = []
    profile = get_round_results_profile(CarouselSlideRole.COVER)
    image, layout = compose_round_results_cover(content, profile)
    prepared.append(_prepared(layout, logical_directory / "00-cover.png", image))

    position = 1
    profile = get_round_results_profile(CarouselSlideRole.SUMMARY)
    image, layout = compose_round_results_summary(content, position, profile)
    prepared.append(_prepared(layout, logical_directory / "01-summary.png", image))

    pages = paginate_results(content.matches)
    for page_number, results in enumerate(pages, start=1):
        position += 1
        profile = get_round_results_profile(CarouselSlideRole.RESULT_BOARD)
        image, layout = compose_round_results_board(
            content,
            results,
            position,
            page_number,
            len(pages),
            profile,
            crest_map,
        )
        prepared.append(
            _prepared(
                layout,
                logical_directory / f"{position:02d}-results-{page_number}.png",
                image,
            )
        )

    position += 1
    profile = get_round_results_profile(CarouselSlideRole.HIGHLIGHTS)
    image, layout = compose_round_results_highlights(
        content, position, profile, crest_map
    )
    prepared.append(
        _prepared(layout, logical_directory / f"{position:02d}-highlights.png", image)
    )

    position += 1
    profile = get_round_results_profile(CarouselSlideRole.CTA)
    image, layout = compose_round_results_cta(content, position, profile)
    prepared.append(
        _prepared(layout, logical_directory / f"{position:02d}-cta.png", image)
    )
    return tuple(prepared)


_ADAPTERS = (
    CarouselFormatAdapter(
        ContentItem.ContentType.WEEKEND_RADAR,
        validate_weekend_radar_carousel,
        CAROUSEL_PRESENTATION_PROFILES,
        _weekend_provenance,
        _prepare_weekend_slides,
    ),
    CarouselFormatAdapter(
        ContentItem.ContentType.ROUND_IN_60,
        validate_round_results_carousel,
        ROUND_RESULTS_PRESENTATION_PROFILES,
        _round_provenance,
        _prepare_round_results_slides,
        True,
    ),
)
CAROUSEL_FORMAT_ADAPTERS = MappingProxyType(
    {adapter.content_type: adapter for adapter in _ADAPTERS}
)


def get_carousel_format_adapter(content_type):
    try:
        return CAROUSEL_FORMAT_ADAPTERS[content_type]
    except (KeyError, TypeError) as exc:
        raise CarouselInputError(
            f"Static carousels do not support content format {content_type!r}."
        ) from exc


def registered_carousel_formats():
    return tuple(CAROUSEL_FORMAT_ADAPTERS)


def _manifest_bytes(content, prepared, adapter):
    slides = []
    for slide in prepared:
        entry = {
            "artifact_path": slide.logical_path.as_posix(),
            "file_size_bytes": len(slide.value),
            "format": "png",
            "height": 1350,
            "position": slide.layout.position,
            "role": slide.layout.role.value,
            "sha256": slide.sha256,
            "width": 1080,
        }
        if slide.layout.rank is not None:
            entry["rank"] = slide.layout.rank
            entry["match_id"] = slide.layout.match_id
        if adapter.include_match_ids and slide.layout.match_ids:
            entry["match_ids"] = list(slide.layout.match_ids)
        slides.append(entry)
    manifest = {
        "carousel_format": adapter.content_type,
        "content_item_id": content.content_item_id,
        "content_key": content.content_key,
        "renderer_name": RENDERER_NAME,
        "renderer_version": RENDERER_VERSION,
        "slide_count": len(prepared),
        "slides": slides,
        "surface": CarouselSurface.POST.value,
        "version": MANIFEST_VERSION,
    }
    return (
        json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _absolute_path(root, logical_path):
    value = (root / Path(*logical_path.parts)).resolve()
    if not value.is_relative_to(root):
        raise CarouselRenderError("Carousel artifact path escapes the artifact root.")
    return value


def _validate_existing_bytes(paths_and_values):
    for path, value in paths_and_values:
        if path.exists() and path.read_bytes() != value:
            raise CarouselRenderError(
                "Carousel artifact path already contains different bytes; "
                "refusing overwrite."
            )


def _result(render, *, root):
    slide_rows = render.slides.prefetch_related("match_provenance").order_by(
        "position", "id"
    )
    slides = tuple(
        CarouselSlideResult(
            position=slide.position,
            role=CarouselSlideRole(slide.role),
            rank=slide.rank,
            match_id=slide.match_id,
            match_ids=tuple(
                row.match_id
                for row in slide.match_provenance.all()
            ) or ((slide.match_id,) if slide.match_id is not None else ()),
            path=_absolute_path(root, PurePosixPath(slide.artifact_path)),
            artifact_path=slide.artifact_path,
            width=slide.width,
            height=slide.height,
            format=slide.format,
            sha256=slide.sha256,
            file_size_bytes=slide.file_size_bytes,
            carousel_slide_render_id=slide.pk,
        )
        for slide in slide_rows
    )
    return CarouselRenderResult(
        content_key=render.content_item.content_key,
        surface=CarouselSurface.POST,
        carousel_format=render.carousel_format,
        renderer_name=render.renderer_name,
        renderer_version=render.renderer_version,
        render_key=render.render_key,
        slides=slides,
        manifest_path=_absolute_path(root, PurePosixPath(render.manifest_path)),
        manifest_artifact_path=render.manifest_path,
        manifest_sha256=render.manifest_sha256,
        manifest_file_size_bytes=render.manifest_file_size_bytes,
        carousel_render_id=render.pk,
    )


def render_carousel(
    content_item,
    *,
    artifact_root=None,
    asset_root=None,
    artifact_directory=None,
    presentation_context=None,
):
    """Render one persisted content item through the explicit carousel registry."""

    created_paths = []
    try:
        if not isinstance(content_item, ContentItem) or content_item.pk is None:
            raise CarouselInputError("A persisted ContentItem is required.")
        try:
            stored_item = (
                ContentItem.objects.select_related(
                    "primary_match",
                    "primary_match__home_team",
                    "primary_match__away_team",
                    "primary_match__tournament",
                    "prediction_snapshot",
                )
                .get(pk=content_item.pk)
            )
        except ContentItem.DoesNotExist as exc:
            raise CarouselInputError("ContentItem is no longer persisted.") from exc
        context = presentation_context or RenderPresentationContext()
        adapter = get_carousel_format_adapter(stored_item.content_type)
        content = adapter.validator(
            stored_item, presentation_context=context
        )

        team_ids = _team_ids(content)
        bundle = resolve_team_crest_set(team_ids, asset_root=asset_root)
        crest_map = dict(bundle.team_crests)
        identity = _render_identity(stored_item, content, crest_map, adapter)
        logical_directory = _logical_directory(
            content.content_key, identity, artifact_directory
        )
        manifest_logical_path = logical_directory / "manifest.json"
        render_identity = hashlib.sha256(
            f"{identity}\0{manifest_logical_path.as_posix()}".encode("utf-8")
        ).hexdigest()
        render_key = f"carousel:{adapter.content_type}:{render_identity}"

        # All validation, asset resolution, composition and PNG decoding happen
        # before the first final artifact or database row is written.
        prepared = adapter.prepare_slides(content, logical_directory, crest_map)
        manifest_value = _manifest_bytes(content, prepared, adapter)
        manifest_sha256 = hashlib.sha256(manifest_value).hexdigest()
        root = Path(artifact_root or settings.BASE_DIR).resolve()
        final_values = tuple(
            (_absolute_path(root, slide.logical_path), slide.value)
            for slide in prepared
        ) + (( _absolute_path(root, manifest_logical_path), manifest_value),)
        _validate_existing_bytes(final_values)

        stage_parent = _absolute_path(root, logical_directory).parent
        stage_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".gc005-carousel-stage-", dir=stage_parent
        ) as stage_name:
            stage = Path(stage_name)
            staged = []
            for index, (_target, value) in enumerate(final_values):
                staged_path = stage / f"{index:02d}.artifact"
                staged_path.write_bytes(value)
                staged.append(staged_path)

            with transaction.atomic():
                locked_item = ContentItem.objects.select_for_update().get(
                    pk=stored_item.pk
                )
                locked_adapter = get_carousel_format_adapter(locked_item.content_type)
                locked_content = locked_adapter.validator(
                    locked_item, presentation_context=context
                )
                if (
                    locked_adapter != adapter
                    or locked_item.structured_payload != stored_item.structured_payload
                    or locked_item.payload_version != stored_item.payload_version
                    or locked_content != content
                ):
                    raise CarouselRenderError(
                        "Carousel content or provenance changed during rendering."
                    )

                for staged_path, (target, _value) in zip(staged, final_values):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        continue
                    os.replace(staged_path, target)
                    created_paths.append(target)

                metadata = {
                    "content_item": locked_item,
                    "carousel_format": adapter.content_type,
                    "slide_count": len(prepared),
                    "manifest_path": manifest_logical_path.as_posix(),
                    "manifest_sha256": manifest_sha256,
                    "manifest_file_size_bytes": len(manifest_value),
                    "renderer_name": RENDERER_NAME,
                    "renderer_version": RENDERER_VERSION,
                }
                render, created = CarouselRender.objects.get_or_create(
                    render_key=render_key,
                    defaults=metadata,
                )
                expected_render = {
                    "content_item_id": locked_item.pk,
                    "carousel_format": adapter.content_type,
                    "slide_count": len(prepared),
                    "manifest_path": manifest_logical_path.as_posix(),
                    "manifest_sha256": manifest_sha256,
                    "manifest_file_size_bytes": len(manifest_value),
                    "renderer_name": RENDERER_NAME,
                    "renderer_version": RENDERER_VERSION,
                }
                if not created and {
                    name: getattr(render, name) for name in expected_render
                } != expected_render:
                    raise CarouselRenderError(
                        "Existing carousel render identity has conflicting metadata."
                    )

                expected_slides = []
                for slide in prepared:
                    values = {
                        "carousel_render": render,
                        "position": slide.layout.position,
                        "role": slide.layout.role.value,
                        "match_id": slide.layout.match_id,
                        "rank": slide.layout.rank,
                        "artifact_path": slide.logical_path.as_posix(),
                        "width": 1080,
                        "height": 1350,
                        "format": CarouselSlideRender.Format.PNG,
                        "sha256": slide.sha256,
                        "file_size_bytes": len(slide.value),
                    }
                    candidate = CarouselSlideRender(**values)
                    candidate.full_clean(
                        validate_unique=False,
                        validate_constraints=False,
                    )
                    expected_slides.append(values)
                if created:
                    for prepared_slide, values in zip(prepared, expected_slides):
                        slide_row = CarouselSlideRender.objects.create(**values)
                        CarouselSlideMatchProvenance.objects.bulk_create(
                            [
                                CarouselSlideMatchProvenance(
                                    slide=slide_row,
                                    match_id=match_id,
                                    position=position,
                                )
                                for position, match_id in enumerate(
                                    prepared_slide.layout.match_ids
                                    if adapter.include_match_ids
                                    else ()
                                )
                            ]
                        )
                else:
                    actual = tuple(
                        (
                            row.position,
                            row.role,
                            row.match_id,
                            row.rank,
                            row.artifact_path,
                            row.width,
                            row.height,
                            row.format,
                            row.sha256,
                            row.file_size_bytes,
                        )
                        for row in render.slides.order_by("position", "id")
                    )
                    expected = tuple(
                        (
                            values["position"],
                            values["role"],
                            values["match_id"],
                            values["rank"],
                            values["artifact_path"],
                            values["width"],
                            values["height"],
                            values["format"],
                            values["sha256"],
                            values["file_size_bytes"],
                        )
                        for values in expected_slides
                    )
                    if actual != expected:
                        raise CarouselRenderError(
                            "Existing carousel slide identity has conflicting metadata."
                        )
                    actual_match_ids = tuple(
                        tuple(
                            row.match_id
                            for row in slide.match_provenance.order_by("position", "id")
                        )
                        for slide in render.slides.order_by("position", "id")
                    )
                    expected_match_ids = tuple(
                        slide.layout.match_ids if adapter.include_match_ids else ()
                        for slide in prepared
                    )
                    if actual_match_ids != expected_match_ids:
                        raise CarouselRenderError(
                            "Existing carousel slide provenance has conflicting metadata."
                        )
        created_paths.clear()
        return _result(render, root=root)
    except CarouselRenderError:
        for path in reversed(created_paths):
            if path.exists():
                path.unlink()
        raise
    except (
        CarouselInputError,
        ValidationError,
        GraphicLayoutError,
        MissingTeamCrest,
        OSError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        for path in reversed(created_paths):
            if path.exists():
                path.unlink()
        raise CarouselRenderError(f"{type(exc).__name__}: {exc}") from exc
