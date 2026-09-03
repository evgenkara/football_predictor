"""Atomic deterministic renderer for ordered Weekend Radar PNG carousels."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile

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
    validate_weekend_radar_carousel,
)
from content_engine.graphics.layout import GraphicLayoutError
from content_engine.graphics.renderer import (
    _draw_crest,
    _draw_text,
    _mix,
    _png_bytes,
    _safe_component,
)
from content_engine.models import CarouselRender, CarouselSlideRender, ContentItem
from content_engine.rendering.layout import Bounds, FontBook
from content_engine.rendering.presentation import RenderPresentationContext


RENDERER_NAME = "magicscore_carousel"
RENDERER_VERSION = "gc004.v1"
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


def _render_identity(content_item, content, crest_map):
    provenance = [
        {
            "position": fixture.rank - 1,
            "rank": fixture.rank,
            "match_id": fixture.match_id,
            "prediction_snapshot_id": fixture.prediction_snapshot_id,
        }
        for fixture in content.matches
    ]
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
            for role, profile in CAROUSEL_PRESENTATION_PROFILES.items()
        ],
        "provenance": provenance,
        "renderer_name": RENDERER_NAME,
        "renderer_version": RENDERER_VERSION,
        "surface": CarouselSurface.POST.value,
    }
    serialized = json.dumps(
        identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


def _prepare_slides(content, logical_directory, crest_map):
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


def _manifest_bytes(content, prepared):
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
        slides.append(entry)
    manifest = {
        "carousel_format": ContentItem.ContentType.WEEKEND_RADAR,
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
    slides = tuple(
        CarouselSlideResult(
            position=slide.position,
            role=CarouselSlideRole(slide.role),
            rank=slide.rank,
            match_id=slide.match_id,
            path=_absolute_path(root, PurePosixPath(slide.artifact_path)),
            artifact_path=slide.artifact_path,
            width=slide.width,
            height=slide.height,
            format=slide.format,
            sha256=slide.sha256,
            file_size_bytes=slide.file_size_bytes,
            carousel_slide_render_id=slide.pk,
        )
        for slide in render.slides.order_by("position", "id")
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
    """Render one persisted Weekend Radar as cover, ranked matches, CTA, manifest."""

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
        content = validate_weekend_radar_carousel(
            stored_item, presentation_context=context
        )

        team_ids = tuple(
            team_id
            for fixture in content.matches
            for team_id in (fixture.home_team_id, fixture.away_team_id)
        )
        bundle = resolve_team_crest_set(team_ids, asset_root=asset_root)
        crest_map = dict(bundle.team_crests)
        identity = _render_identity(stored_item, content, crest_map)
        logical_directory = _logical_directory(
            content.content_key, identity, artifact_directory
        )
        manifest_logical_path = logical_directory / "manifest.json"
        render_identity = hashlib.sha256(
            f"{identity}\0{manifest_logical_path.as_posix()}".encode("utf-8")
        ).hexdigest()
        render_key = f"carousel:weekend_radar:{render_identity}"

        # All validation, asset resolution, composition and PNG decoding happen
        # before the first final artifact or database row is written.
        prepared = _prepare_slides(content, logical_directory, crest_map)
        manifest_value = _manifest_bytes(content, prepared)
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
            prefix=".gc004-carousel-stage-", dir=stage_parent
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
                locked_content = validate_weekend_radar_carousel(
                    locked_item, presentation_context=context
                )
                if (
                    locked_item.structured_payload != stored_item.structured_payload
                    or locked_item.payload_version != stored_item.payload_version
                    or locked_content != content
                ):
                    raise CarouselRenderError(
                        "Weekend Radar content or provenance changed during rendering."
                    )

                for staged_path, (target, _value) in zip(staged, final_values):
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if target.exists():
                        continue
                    os.replace(staged_path, target)
                    created_paths.append(target)

                metadata = {
                    "content_item": locked_item,
                    "carousel_format": CarouselRender.CarouselFormat.WEEKEND_RADAR,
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
                    "carousel_format": CarouselRender.CarouselFormat.WEEKEND_RADAR,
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
                    for values in expected_slides:
                        CarouselSlideRender.objects.create(**values)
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
