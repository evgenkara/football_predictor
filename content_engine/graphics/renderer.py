"""Synchronous deterministic PNG renderer for Magicscore static graphics."""

from io import BytesIO
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
from types import MappingProxyType

from django.conf import settings
from django.db import transaction
from PIL import Image, ImageDraw, UnidentifiedImageError

from content_engine.assets.models import RenderAssetBundle, RenderCrestAsset
from content_engine.assets.resolver import MissingTeamCrest, resolve_team_crests
from content_engine.graphics.layout import (
    GraphicLayoutError,
    GraphicTextElement,
    build_match_preview_layout,
    build_prediction_card_layout,
    build_stat_battle_layout,
)
from content_engine.graphics.models import GraphicRenderResult, GraphicSurface
from content_engine.graphics.presentation import (
    coerce_graphic_surface,
    get_graphic_presentation_profile,
)
from content_engine.graphics.validation import (
    GraphicInputError,
    UnsupportedGraphicFormat,
    validate_match_preview_card,
    validate_prediction_card,
    validate_stat_battle_card,
)
from content_engine.models import ContentItem, GraphicRender
from content_engine.rendering.layout import Bounds, FontBook
from content_engine.rendering.presentation import RenderPresentationContext


RENDERER_NAME = "magicscore_graphic"
RENDERER_VERSION = "gc003.v1"
GRAPHIC_ARTIFACT_ROOT = PurePosixPath("artifacts/content/graphics")


class GraphicRenderError(Exception):
    """A controlled static-graphic render failure."""


def _safe_component(value):
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "-", value).strip("-._")
    return cleaned[:80] or "graphic"


def _mix(first, second, ratio):
    return tuple(
        round(a * (1 - ratio) + b * ratio) for a, b in zip(first, second)
    )


def _rounded_surface(draw, bounds, *, fill, outline, width=2, radius=34):
    draw.rounded_rectangle(
        (bounds.left, bounds.top, bounds.right, bounds.bottom),
        radius=radius,
        fill=fill,
        outline=outline,
        width=width,
    )


def _build_background(profile):
    visual = profile.visual
    width, height = profile.spec.width, profile.spec.height
    image = Image.new("RGB", (width, height), visual.background)
    draw = ImageDraw.Draw(image)
    bands = 96
    for index in range(bands):
        ratio = index / (bands - 1)
        color = _mix(visual.background, visual.background_secondary, ratio)
        top = round(index * height / bands)
        bottom = round((index + 1) * height / bands)
        draw.rectangle((0, top, width, bottom), fill=color)

    grid_color = _mix(
        visual.line,
        visual.background,
        0.72 if visual.high_key else 0.42,
    )
    spacing = 90 if profile.surface == GraphicSurface.POST else 108
    if visual.high_key:
        for x in range(0, width, spacing):
            draw.line((x, 0, x, height), fill=grid_color, width=1)
    else:
        for x in range(-height, width + height, spacing):
            draw.line((x, 0, x + height, height), fill=grid_color, width=1)
    for y in range(0, height, spacing):
        draw.line((0, y, width, y), fill=grid_color, width=1)

    glow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    if visual.high_key:
        glow_draw.rectangle((0, 0, width // 2, height), fill=(*visual.primary, 7))
        glow_draw.rectangle((width // 2, 0, width, height), fill=(*visual.secondary, 6))
    else:
        glow_draw.ellipse(
            (-280, -200, 610, 690),
            fill=(*visual.primary, 28),
        )
        glow_draw.ellipse(
            (560, height - 660, 1370, height + 140),
            fill=(*visual.secondary, 24),
        )
    return Image.alpha_composite(image.convert("RGBA"), glow).convert("RGB")


def _draw_text(draw, element: GraphicTextElement, fonts):
    font = fonts.load(element.fit.font_size)
    line_boxes = [draw.textbbox((0, 0), line or " ", font=font) for line in element.fit.lines]
    heights = [box[3] - box[1] for box in line_boxes]
    total_height = sum(heights) + element.spacing * max(0, len(heights) - 1)
    y = element.bounds.top + max(0, (element.bounds.height - total_height) // 2)
    for line, box, height in zip(element.fit.lines, line_boxes, heights):
        width = box[2] - box[0]
        if element.align == "left":
            x = element.bounds.left - box[0]
        else:
            x = element.bounds.left + (element.bounds.width - width) // 2 - box[0]
        draw.text((x, y - box[1]), line, font=font, fill=element.color)
        y += height + element.spacing


def _contained_size(source_size, bounds):
    scale = min(bounds.width / source_size[0], bounds.height / source_size[1])
    return max(1, round(source_size[0] * scale)), max(1, round(source_size[1] * scale))


def _draw_crest(image, crest: RenderCrestAsset, bounds: Bounds, *, visual):
    panel = Bounds(bounds.left + 12, bounds.top + 12, bounds.right - 12, bounds.bottom - 12)
    draw = ImageDraw.Draw(image)
    shadow = Bounds(panel.left + 8, panel.top + 12, panel.right + 8, panel.bottom + 12)
    draw.ellipse(
        (shadow.left, shadow.top, shadow.right, shadow.bottom),
        fill=_mix(visual.shadow, visual.background, 0.25),
    )
    draw.ellipse(
        (panel.left, panel.top, panel.right, panel.bottom),
        fill=visual.surface,
        outline=visual.line,
        width=3,
    )
    with Image.open(crest.path) as source:
        source.load()
        rgba = source.convert("RGBA")
    inner = Bounds(panel.left + 34, panel.top + 34, panel.right - 34, panel.bottom - 34)
    size = _contained_size(rgba.size, inner)
    resized = rgba.resize(size, Image.Resampling.LANCZOS)
    left = inner.left + (inner.width - resized.width) // 2
    top = inner.top + (inner.height - resized.height) // 2
    image.paste(resized, (left, top), resized)


def compose_prediction_card(content, profile, assets):
    if not isinstance(assets, RenderAssetBundle):
        raise TypeError("assets must be a RenderAssetBundle.")
    image = _build_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_prediction_card_layout(content, profile, draw, fonts=fonts)
    visual = profile.visual

    safe = profile.spec.safe_bounds
    draw.line(
        (safe.left, profile.title_bounds.bottom + 8, safe.right, profile.title_bounds.bottom + 8),
        fill=visual.line,
        width=2,
    )
    draw.line(
        (safe.left, profile.title_bounds.bottom + 8, safe.left + 150, profile.title_bounds.bottom + 8),
        fill=visual.primary,
        width=5,
    )
    _rounded_surface(
        draw,
        profile.prediction_panel,
        fill=visual.surface,
        outline=visual.primary,
        width=3,
        radius=42,
    )
    accent_height = 10
    draw.rounded_rectangle(
        (
            profile.prediction_panel.left + 42,
            profile.prediction_panel.top,
            profile.prediction_panel.right - 42,
            profile.prediction_panel.top + accent_height,
        ),
        radius=5,
        fill=visual.primary,
    )

    _draw_crest(image, assets.home_crest, profile.home_crest_bounds, visual=visual)
    _draw_crest(image, assets.away_crest, profile.away_crest_bounds, visual=visual)
    for element in layout.text_elements:
        _draw_text(draw, element, fonts)

    # A restrained brand mark reinforces identity without importing video motifs.
    mark = profile.logo_bounds
    mark_radius = mark.width // 2
    mark_x = mark.left + mark_radius
    mark_y = mark.top + mark.height // 2
    draw.ellipse(
        (mark_x - mark_radius, mark_y - mark_radius, mark_x + mark_radius, mark_y + mark_radius),
        outline=visual.primary,
        width=4,
    )
    draw.line(
        (mark_x - 9, mark_y + 4, mark_x, mark_y - 8, mark_x + 9, mark_y + 4),
        fill=visual.primary,
        width=4,
        joint="curve",
    )
    return image, layout


def compose_match_preview_card(content, profile, assets):
    if not isinstance(assets, RenderAssetBundle):
        raise TypeError("assets must be a RenderAssetBundle.")
    image = _build_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_match_preview_layout(content, profile, draw, fonts=fonts)
    visual = profile.visual

    safe = profile.spec.safe_bounds
    draw.line(
        (safe.left, profile.title_bounds.bottom + 8, safe.right, profile.title_bounds.bottom + 8),
        fill=visual.line,
        width=2,
    )
    draw.line(
        (safe.left, profile.title_bounds.bottom + 8, safe.left + 210, profile.title_bounds.bottom + 8),
        fill=visual.primary,
        width=6,
    )

    # Static matchday geometry: a restrained centre-circle and halfway line sit
    # behind the fixture lockup without copying video scene composition.
    fixture_top = min(profile.home_crest_bounds.top, profile.away_crest_bounds.top) - 22
    fixture_bottom = max(profile.home_team_bounds.bottom, profile.away_team_bounds.bottom) + 10
    draw.rounded_rectangle(
        (safe.left + 10, fixture_top, safe.right - 10, fixture_bottom),
        radius=48,
        fill=_mix(visual.surface, visual.background, 0.18),
        outline=visual.line,
        width=2,
    )
    centre_x = profile.spec.width // 2
    centre_y = (profile.versus_bounds.top + profile.versus_bounds.bottom) // 2
    ring_radius = 80 if profile.surface == GraphicSurface.POST else 68
    draw.ellipse(
        (
            centre_x - ring_radius,
            centre_y - ring_radius,
            centre_x + ring_radius,
            centre_y + ring_radius,
        ),
        outline=_mix(visual.primary, visual.surface, 0.42),
        width=3,
    )
    if profile.surface == GraphicSurface.POST:
        draw.line(
            (centre_x, fixture_top + 28, centre_x, fixture_bottom - 28),
            fill=_mix(visual.line, visual.surface, 0.35),
            width=2,
        )
    else:
        draw.line(
            (safe.left + 38, centre_y, safe.right - 38, centre_y),
            fill=_mix(visual.line, visual.surface, 0.35),
            width=2,
        )

    _rounded_surface(
        draw,
        profile.preview_panel,
        fill=_mix(visual.surface, visual.background_secondary, 0.12),
        outline=visual.primary,
        width=3,
        radius=34,
    )
    for index in range(1, len(content.preview_facts)):
        divider_y = profile.preview_fact_bounds[index].top - 10
        draw.line(
            (
                profile.preview_panel.left + 38,
                divider_y,
                profile.preview_panel.right - 38,
                divider_y,
            ),
            fill=visual.line,
            width=2,
        )

    _draw_crest(image, assets.home_crest, profile.home_crest_bounds, visual=visual)
    _draw_crest(image, assets.away_crest, profile.away_crest_bounds, visual=visual)
    for element in layout.text_elements:
        _draw_text(draw, element, fonts)

    mark = profile.logo_bounds
    mark_radius = mark.width // 2
    mark_x = mark.left + mark_radius
    mark_y = mark.top + mark.height // 2
    draw.ellipse(
        (mark_x - mark_radius, mark_y - mark_radius, mark_x + mark_radius, mark_y + mark_radius),
        outline=visual.primary,
        width=4,
    )
    draw.line(
        (mark_x - 9, mark_y + 4, mark_x, mark_y - 8, mark_x + 9, mark_y + 4),
        fill=visual.primary,
        width=4,
        joint="curve",
    )
    return image, layout


def compose_stat_battle_card(content, profile, assets):
    if not isinstance(assets, RenderAssetBundle):
        raise TypeError("assets must be a RenderAssetBundle.")
    image = _build_background(profile)
    draw = ImageDraw.Draw(image)
    fonts = FontBook()
    layout = build_stat_battle_layout(content, profile, draw, fonts=fonts)
    visual = profile.visual
    safe = profile.spec.safe_bounds

    draw.line(
        (safe.left, profile.title_bounds.bottom + 6, safe.right, profile.title_bounds.bottom + 6),
        fill=visual.line,
        width=2,
    )
    draw.line(
        (safe.left, profile.title_bounds.bottom + 6, safe.left + 190, profile.title_bounds.bottom + 6),
        fill=visual.primary,
        width=5,
    )

    # The light comparison laboratory is a balanced split, with neither team
    # treated as the visual default. Metrics remain the dominant card content.
    header_top = min(profile.home_crest_bounds.top, profile.away_crest_bounds.top) - 10
    header_bottom = max(profile.home_team_bounds.bottom, profile.away_team_bounds.bottom) + 4
    draw.rounded_rectangle(
        (safe.left + 10, header_top, safe.right - 10, header_bottom),
        radius=34,
        fill=_mix(visual.surface, visual.background, 0.16),
        outline=visual.line,
        width=2,
    )
    centre_x = profile.spec.width // 2
    draw.line(
        (centre_x, header_top + 22, centre_x, header_bottom - 22),
        fill=_mix(visual.line, visual.surface, 0.30),
        width=2,
    )

    _rounded_surface(
        draw,
        profile.metric_panel_bounds,
        fill=_mix(visual.surface_alt, visual.background, 0.32),
        outline=visual.line,
        width=2,
        radius=32,
    )
    for index, row in enumerate(profile.metric_row_bounds):
        draw.rounded_rectangle(
            (row.left, row.top, row.right, row.bottom),
            radius=22,
            fill=visual.surface,
            outline=_mix(visual.line, visual.surface, 0.24),
            width=2,
        )
        if index:
            marker_y = row.top - 5
            draw.ellipse(
                (centre_x - 3, marker_y - 3, centre_x + 3, marker_y + 3),
                fill=visual.accent,
            )

    for bar in layout.comparison_bars:
        track = bar.track_bounds
        draw.rounded_rectangle(
            (track.left, track.top, track.right, track.bottom),
            radius=track.height // 2,
            fill=visual.surface_alt,
        )
        fill = bar.fill_bounds
        if fill.width:
            draw.rounded_rectangle(
                (fill.left, fill.top, fill.right, fill.bottom),
                radius=min(fill.height // 2, max(1, fill.width // 2)),
                fill=visual.home_side if bar.side == "home" else visual.away_side,
            )
    draw.line(
        (
            centre_x,
            profile.metric_row_bounds[0].top + 40,
            centre_x,
            profile.metric_row_bounds[-1].bottom - 12,
        ),
        fill=_mix(visual.line, visual.surface, 0.12),
        width=2,
    )

    _draw_crest(image, assets.home_crest, profile.home_crest_bounds, visual=visual)
    _draw_crest(image, assets.away_crest, profile.away_crest_bounds, visual=visual)
    for element in layout.text_elements:
        _draw_text(draw, element, fonts)

    mark = profile.logo_bounds
    mark_radius = mark.width // 2
    mark_x = mark.left + mark_radius
    mark_y = mark.top + mark.height // 2
    draw.ellipse(
        (mark_x - mark_radius, mark_y - mark_radius, mark_x + mark_radius, mark_y + mark_radius),
        outline=visual.primary,
        width=4,
    )
    draw.line(
        (mark_x - 9, mark_y + 4, mark_x, mark_y - 8, mark_x + 9, mark_y + 4),
        fill=visual.primary,
        width=4,
        joint="curve",
    )
    return image, layout


@dataclass(frozen=True, slots=True)
class GraphicFormatAdapter:
    content_type: str
    validator: object
    compositor: object


_ADAPTERS = (
    GraphicFormatAdapter(
        ContentItem.ContentType.PREDICTION_OF_DAY,
        validate_prediction_card,
        compose_prediction_card,
    ),
    GraphicFormatAdapter(
        ContentItem.ContentType.MATCH_PREVIEW,
        validate_match_preview_card,
        compose_match_preview_card,
    ),
    GraphicFormatAdapter(
        ContentItem.ContentType.STAT_BATTLE,
        validate_stat_battle_card,
        compose_stat_battle_card,
    ),
)
GRAPHIC_FORMAT_ADAPTERS = MappingProxyType(
    {adapter.content_type: adapter for adapter in _ADAPTERS}
)


def _format_adapter(content_type):
    try:
        return GRAPHIC_FORMAT_ADAPTERS[content_type]
    except (KeyError, TypeError) as exc:
        raise UnsupportedGraphicFormat(
            f"Static graphics do not support content format {content_type!r}."
        ) from exc


def _png_bytes(image, *, expected_size):
    if image.mode not in {"RGB", "RGBA"} or image.size != expected_size:
        raise GraphicRenderError("Composed graphic has invalid mode or dimensions.")
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=False, compress_level=9)
    value = buffer.getvalue()
    try:
        with Image.open(BytesIO(value)) as probe:
            if probe.format != "PNG" or probe.size != expected_size:
                raise GraphicRenderError("Rendered PNG failed media validation.")
            if probe.mode not in {"RGB", "RGBA"}:
                raise GraphicRenderError("Rendered PNG has an unsupported color mode.")
            probe.verify()
    except (UnidentifiedImageError, OSError) as exc:
        raise GraphicRenderError("Rendered PNG cannot be decoded.") from exc
    return value


def _render_identity(content_item, content, surface, profile, assets):
    identity = {
        "asset_sha256": [assets.home_crest.sha256, assets.away_crest.sha256],
        "content_item_id": content_item.pk,
        "content_key": content.content_key,
        "payload": content_item.structured_payload,
        "payload_version": content_item.payload_version,
        "prediction_snapshot_id": content.prediction_snapshot_id,
        "profile_key": profile.key,
        "profile_theme_key": profile.visual.key,
        "profile_hierarchy": profile.central_hierarchy,
        "renderer_name": RENDERER_NAME,
        "renderer_version": RENDERER_VERSION,
        "surface": surface.value,
    }
    serialized = json.dumps(
        identity,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _logical_artifact_path(content_key, surface, identity, requested=None):
    if requested is None:
        filename = f"{_safe_component(content_key)}--{identity[:20]}.png"
        return GRAPHIC_ARTIFACT_ROOT / surface.value / filename
    try:
        path = PurePosixPath(requested)
    except TypeError as exc:
        raise GraphicRenderError("artifact_path must be a relative logical path.") from exc
    raw = str(requested)
    if (
        path.is_absolute()
        or raw.startswith(("~", "\\"))
        or "\\" in raw
        or ":" in raw
        or ".." in path.parts
        or "." in path.parts
        or path.parts[:3] != GRAPHIC_ARTIFACT_ROOT.parts
        or path.suffix.lower() != ".png"
    ):
        raise GraphicRenderError(
            "artifact_path must be a safe PNG path under artifacts/content/graphics/."
        )
    return path


def _write_idempotent(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != value:
            raise GraphicRenderError(
                "Artifact path already contains different bytes; refusing overwrite."
            )
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".png", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(value)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _result(render, *, absolute_path):
    return GraphicRenderResult(
        content_key=render.content_item.content_key,
        surface=GraphicSurface(render.surface),
        path=absolute_path,
        artifact_path=render.artifact_path,
        width=render.width,
        height=render.height,
        format=render.format,
        renderer_name=render.renderer_name,
        renderer_version=render.renderer_version,
        sha256=render.sha256,
        file_size_bytes=render.file_size_bytes,
        render_key=render.render_key,
        prediction_snapshot_id=render.content_item.prediction_snapshot_id,
        graphic_render_id=render.pk,
    )


def render_graphic(
    content_item,
    *,
    surface=GraphicSurface.POST,
    artifact_root=None,
    asset_root=None,
    artifact_path=None,
    presentation_context=None,
):
    """Render one supported persisted content item as a POST or STORY PNG."""

    try:
        selected_surface = coerce_graphic_surface(surface)
        if not isinstance(content_item, ContentItem) or content_item.pk is None:
            raise GraphicInputError("A persisted ContentItem is required.")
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
            raise GraphicInputError("ContentItem is no longer persisted.") from exc
        adapter = _format_adapter(stored_item.content_type)
        content = adapter.validator(
            stored_item,
            presentation_context=presentation_context or RenderPresentationContext(),
        )
        assets = resolve_team_crests(
            home_team_id=content.home_team_id,
            away_team_id=content.away_team_id,
            asset_root=asset_root,
        )
        profile = get_graphic_presentation_profile(
            selected_surface,
            content_type=adapter.content_type,
        )
        identity = _render_identity(
            stored_item, content, selected_surface, profile, assets
        )
        logical_path = _logical_artifact_path(
            content.content_key,
            selected_surface,
            identity,
            requested=artifact_path,
        )
        render_identity = hashlib.sha256(
            f"{identity}\0{logical_path.as_posix()}".encode("utf-8")
        ).hexdigest()
        render_key = f"graphic:{selected_surface.value}:{render_identity}"
        root = Path(artifact_root or settings.BASE_DIR).resolve()
        absolute_path = (root / Path(*logical_path.parts)).resolve()
        if not absolute_path.is_relative_to(root):
            raise GraphicRenderError("Graphic artifact path escapes the artifact root.")

        image, _layout = adapter.compositor(content, profile, assets)
        value = _png_bytes(image, expected_size=(profile.spec.width, profile.spec.height))
        digest = hashlib.sha256(value).hexdigest()
        _write_idempotent(absolute_path, value)

        metadata = {
            "content_item": stored_item,
            "surface": selected_surface.value,
            "artifact_path": logical_path.as_posix(),
            "width": profile.spec.width,
            "height": profile.spec.height,
            "format": GraphicRender.Format.PNG,
            "sha256": digest,
            "file_size_bytes": len(value),
            "renderer_name": RENDERER_NAME,
            "renderer_version": RENDERER_VERSION,
        }
        with transaction.atomic():
            render, created = GraphicRender.objects.get_or_create(
                render_key=render_key,
                defaults=metadata,
            )
            if not created:
                expected = {
                    "content_item_id": stored_item.pk,
                    "surface": selected_surface.value,
                    "artifact_path": logical_path.as_posix(),
                    "width": profile.spec.width,
                    "height": profile.spec.height,
                    "format": GraphicRender.Format.PNG,
                    "sha256": digest,
                    "file_size_bytes": len(value),
                    "renderer_name": RENDERER_NAME,
                    "renderer_version": RENDERER_VERSION,
                }
                actual = {name: getattr(render, name) for name in expected}
                if actual != expected:
                    raise GraphicRenderError(
                        "Existing graphic render identity has conflicting metadata."
                    )
        return _result(render, absolute_path=absolute_path)
    except GraphicRenderError:
        raise
    except (GraphicInputError, GraphicLayoutError, MissingTeamCrest, OSError, ValueError) as exc:
        raise GraphicRenderError(f"{type(exc).__name__}: {exc}") from exc
