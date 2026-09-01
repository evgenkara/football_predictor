"""Deterministic Pillow composition for FC-005 motion frames."""

from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path

from PIL import Image, ImageDraw

from content_engine.assets.models import RenderAssetBundle
from content_engine.rendering.design import (
    COLORS,
    CONTENT_BOTTOM,
    CONTENT_TOP,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
    TYPOGRAPHY,
)
from content_engine.rendering.layout import Bounds, FontBook, fit_text
from content_engine.rendering.models import SceneType
from content_engine.rendering.motion import frame_time, motion_state, total_frame_count


def probability_bar_width(probability, max_width):
    if isinstance(probability, bool) or not isinstance(probability, (int, float)):
        raise ValueError("Probability must be numeric.")
    if probability < 0 or probability > 1:
        raise ValueError("Probability must be in 0..1.")
    return round(float(probability) * max_width)


def probability_percentage(probability):
    probability_bar_width(probability, 1)
    return int(
        (Decimal(str(probability)) * Decimal("100")).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
    )


def _rgba(color, opacity=1.0):
    return (*color, max(0, min(255, round(255 * opacity))))


PITCH_BOUNDS = Bounds(44, 174, FRAME_WIDTH - 44, 1746)


def contained_size(source_size, bounds):
    width, height = source_size
    if width <= 0 or height <= 0 or bounds.width <= 0 or bounds.height <= 0:
        raise ValueError("Image and placement dimensions must be positive.")
    scale = min(bounds.width / width, bounds.height / height)
    return max(1, round(width * scale)), max(1, round(height * scale))


def match_crest_placements():
    return (
        Bounds(142, 470, 442, 770),
        Bounds(638, 470, 938, 770),
    )


def football_trajectory(progress):
    if isinstance(progress, bool) or not isinstance(progress, (int, float)):
        raise ValueError("Football progress must be numeric.")
    if progress < 0 or progress > 1:
        raise ValueError("Football progress must be in 0..1.")
    x = 216 + 648 * float(progress)
    y = 1510 - 92 * (4 * float(progress) * (1 - float(progress)))
    return round(x, 3), round(y, 3)


class FrameRenderer:
    """One-render composition cache for backgrounds, fonts, and fitted layout."""

    def __init__(self, assets=None):
        if assets is not None and not isinstance(assets, RenderAssetBundle):
            raise TypeError("assets must be a RenderAssetBundle.")
        self.fonts = FontBook()
        self._fits = {}
        self.assets = assets
        self._crest_images = {}
        self.background = self._build_background()

    def _build_background(self):
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), COLORS.background)
        draw = ImageDraw.Draw(image)
        # Banded interpolation avoids per-pixel Python work while remaining deterministic.
        bands = 120
        target = (17, 50, 86)
        for index in range(bands):
            ratio = index / (bands - 1)
            color = tuple(
                round(COLORS.background[channel] * (1.0 - ratio) + target[channel] * ratio)
                for channel in range(3)
            )
            top = round(index * FRAME_HEIGHT / bands)
            bottom = round((index + 1) * FRAME_HEIGHT / bands)
            draw.rectangle((0, top, FRAME_WIDTH, bottom), fill=color)

        # Low-contrast procedural pitch/data motif, always behind readable content.
        motif = COLORS.grid
        draw.rounded_rectangle(
            (PITCH_BOUNDS.left, PITCH_BOUNDS.top, PITCH_BOUNDS.right, PITCH_BOUNDS.bottom),
            radius=72,
            outline=motif,
            width=4,
        )
        draw.line((44, 960, FRAME_WIDTH - 44, 960), fill=motif, width=4)
        draw.ellipse((350, 770, 730, 1150), outline=motif, width=4)
        draw.ellipse((531, 951, 549, 969), fill=COLORS.football_green)
        # Penalty areas and goals make the field read as football at a glance.
        draw.rounded_rectangle((285, 174, 795, 420), radius=20, outline=motif, width=4)
        draw.rectangle((405, 174, 675, 268), outline=motif, width=4)
        draw.arc((430, 330, 650, 550), 15, 165, fill=motif, width=4)
        draw.rounded_rectangle((285, 1500, 795, 1746), radius=20, outline=motif, width=4)
        draw.rectangle((405, 1652, 675, 1746), outline=motif, width=4)
        draw.arc((430, 1370, 650, 1590), 195, 345, fill=motif, width=4)
        draw.arc((24, 154, 170, 300), 0, 90, fill=motif, width=3)
        draw.arc((910, 154, 1056, 300), 90, 180, fill=motif, width=3)
        for x in range(148, FRAME_WIDTH, 196):
            draw.line((x, 174, x, 1746), fill=(18, 34, 54), width=1)
        for y in range(306, 1746, 164):
            draw.line((44, y, FRAME_WIDTH - 44, y), fill=(18, 34, 54), width=1)
        return image

    def _crest_source(self, role):
        if self.assets is None:
            return None
        asset = self.assets.home_crest if role == "home" else self.assets.away_crest
        if role not in self._crest_images:
            with Image.open(asset.path) as source:
                source.load()
                self._crest_images[role] = source.convert("RGBA")
        return self._crest_images[role]

    def _draw_crest(self, layer, draw, role, bounds, progress, *, opacity=1.0):
        source = self._crest_source(role)
        if source is None:
            return
        progress = max(0.0, min(1.0, float(progress)))
        scale = 0.88 + 0.12 * progress
        target = Bounds(
            bounds.left + round(bounds.width * (1 - scale) / 2),
            bounds.top + round(bounds.height * (1 - scale) / 2 + (1 - progress) * 18),
            bounds.right - round(bounds.width * (1 - scale) / 2),
            bounds.bottom - round(bounds.height * (1 - scale) / 2) + round((1 - progress) * 18),
        )
        draw.ellipse(
            (target.left - 22, target.top - 22, target.right + 22, target.bottom + 22),
            fill=_rgba(COLORS.surface_elevated, opacity * progress * 0.82),
            outline=_rgba(COLORS.highlight, opacity * progress * 0.28),
            width=3,
        )
        size = contained_size(source.size, target)
        crest = source.resize(size, Image.Resampling.LANCZOS)
        alpha = crest.getchannel("A").point(lambda value: round(value * opacity * progress))
        crest.putalpha(alpha)
        position = (
            target.left + (target.width - size[0]) // 2,
            target.top + (target.height - size[1]) // 2,
        )
        layer.alpha_composite(crest, position)

    def _draw_ball(self, draw, progress, opacity):
        x, y = football_trajectory(progress)
        radius = 28
        trail = _rgba(COLORS.accent_primary, opacity * 0.32)
        draw.line((216, 1510, x, y), fill=trail, width=5)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=_rgba(COLORS.highlight, opacity))
        points = tuple(
            (
                x + 10 * math.cos(-math.pi / 2 + index * 2 * math.pi / 5),
                y + 10 * math.sin(-math.pi / 2 + index * 2 * math.pi / 5),
            )
            for index in range(5)
        )
        draw.polygon(points, fill=_rgba(COLORS.background, opacity))
        for px, py in points:
            draw.line((px, py, x + (px - x) * 2.1, y + (py - y) * 2.1), fill=_rgba(COLORS.background, opacity), width=3)

    def _font(self, size):
        return self.fonts.load(size)

    def _fit(self, scene, role, text, bounds, *, max_size, min_size, max_lines, spacing=16):
        key = (scene.key, role, text, bounds, max_size, min_size, max_lines, spacing)
        if key not in self._fits:
            measure = ImageDraw.Draw(self.background)
            self._fits[key] = fit_text(
                measure,
                text,
                bounds,
                max_size=max_size,
                min_size=min_size,
                max_lines=max_lines,
                spacing=spacing,
                font_loader=self._font,
            )
        return self._fits[key]

    def _draw_centered(self, draw, fitted, color, *, opacity=1.0, dx=0, dy=0, spacing=16):
        font = self._font(fitted.font_size)
        line_height = draw.textbbox((0, 0), "Ag", font=font)[3]
        total_height = len(fitted.lines) * line_height + (len(fitted.lines) - 1) * spacing
        y = fitted.bounds.top + (fitted.bounds.height - total_height) / 2 + dy
        for line in fitted.lines:
            width = draw.textlength(line, font=font)
            x = fitted.bounds.left + (fitted.bounds.width - width) / 2 + dx
            draw.text((x, y), line, font=font, fill=_rgba(color, opacity))
            y += line_height + spacing

    def _wordmark(self, draw):
        font = self._font(32)
        draw.text((SIDE_SAFE, 92), "MAGICSCORE", font=font, fill=_rgba(COLORS.accent_primary, 0.92))
        draw.rounded_rectangle(
            (FRAME_WIDTH - SIDE_SAFE - 74, 98, FRAME_WIDTH - SIDE_SAFE, 112),
            radius=7,
            fill=_rgba(COLORS.accent_secondary, 0.9),
        )

    def _card(self, draw, state):
        opacity = state.opacity
        dy = state.translate_y
        dx = state.translate_x
        inset = round((1.0 - state.scale) * 80)
        box = (
            SIDE_SAFE + inset + dx,
            CONTENT_TOP + inset + dy,
            FRAME_WIDTH - SIDE_SAFE - inset + dx,
            CONTENT_BOTTOM - inset + dy,
        )
        shadow = (box[0] + 12, box[1] + 18, box[2] + 12, box[3] + 18)
        draw.rounded_rectangle(shadow, radius=48, fill=_rgba(COLORS.shadow, opacity * 0.55))
        draw.rounded_rectangle(
            box,
            radius=48,
            fill=_rgba(COLORS.surface, opacity * 0.97),
            outline=_rgba(COLORS.surface_elevated, opacity),
            width=3,
        )

    def _eyebrow(self, draw, scene, state, text=None):
        label = text or scene.eyebrow
        progress = state.primary_progress
        fitted = self._fit(
            scene,
            "eyebrow",
            label,
            Bounds(SIDE_SAFE + 72, CONTENT_TOP + 62, FRAME_WIDTH - SIDE_SAFE - 72, CONTENT_TOP + 176),
            max_size=TYPOGRAPHY.eyebrow,
            min_size=22,
            max_lines=2,
            spacing=8,
        )
        self._draw_centered(
            draw,
            fitted,
            COLORS.accent_primary,
            opacity=state.opacity * progress,
            dx=state.translate_x,
            dy=state.translate_y + (1 - progress) * 18,
            spacing=8,
        )

    def _draw_brand(self, draw, scene, state):
        progress = state.primary_progress
        brand_font = self._font(TYPOGRAPHY.brand)
        wordmark = "MAGICSCORE"
        width = draw.textlength(wordmark, font=brand_font)
        draw.text(
            ((FRAME_WIDTH - width) / 2, 600 + state.translate_y + (1 - progress) * 34),
            wordmark,
            font=brand_font,
            fill=_rgba(COLORS.text_primary, state.opacity * progress),
        )
        line_width = round(520 * state.accent_progress)
        if line_width:
            left = (FRAME_WIDTH - line_width) / 2
            draw.rounded_rectangle(
                (left, 758 + state.translate_y, left + line_width, 770 + state.translate_y),
                radius=6,
                fill=_rgba(COLORS.accent_primary, state.opacity),
            )
        hook = self._fit(
            scene,
            "body",
            scene.headline,
            Bounds(SIDE_SAFE + 92, 820, FRAME_WIDTH - SIDE_SAFE - 92, 1110),
            max_size=TYPOGRAPHY.body,
            min_size=28,
            max_lines=5,
            spacing=14,
        )
        self._draw_centered(
            draw,
            hook,
            COLORS.text_secondary,
            opacity=state.opacity * state.body_progress,
            dy=state.translate_y + (1 - state.body_progress) * 20,
            spacing=14,
        )
        self._draw_ball(draw, state.accent_progress, state.opacity)

    def _draw_match(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        parts = scene.headline.splitlines()
        home = parts[0] if parts else scene.headline
        away = parts[-1] if len(parts) > 1 else ""
        home_crest, away_crest = match_crest_placements()
        self._draw_crest(layer, draw, "home", home_crest, state.primary_progress, opacity=state.opacity)
        self._draw_crest(layer, draw, "away", away_crest, state.secondary_progress, opacity=state.opacity)
        rows = (
            ("home", home, Bounds(112, 800, 468, 1030), state.primary_progress),
            ("versus", "VS", Bounds(470, 705, 610, 920), state.secondary_progress),
            ("away", away, Bounds(612, 800, 968, 1030), state.body_progress),
        )
        for role, text, bounds, progress in rows:
            fitted = self._fit(
                scene,
                role,
                text,
                bounds,
                max_size=64 if role != "versus" else 42,
                min_size=28,
                max_lines=3,
                spacing=12,
            )
            color = COLORS.text_secondary if role == "versus" else COLORS.text_primary
            direction = -1 if role == "home" else 1
            self._draw_centered(
                draw,
                fitted,
                color,
                opacity=state.opacity * progress,
                dx=state.translate_x + direction * (1 - progress) * 30,
                dy=state.translate_y,
                spacing=12,
            )
        context = self._fit(
            scene,
            "metric",
            scene.body,
            Bounds(SIDE_SAFE + 100, 1110, FRAME_WIDTH - SIDE_SAFE - 100, 1280),
            max_size=TYPOGRAPHY.metric,
            min_size=26,
            max_lines=3,
        )
        self._draw_centered(
            draw,
            context,
            COLORS.text_secondary,
            opacity=state.opacity * state.accent_progress,
            dy=state.translate_y + (1 - state.accent_progress) * 16,
        )

    def _draw_signal(self, layer, draw, scene, state, *, primary):
        self._eyebrow(draw, scene, state)
        crest_bounds = {
            "home": (Bounds(450, 410, 630, 590),),
            "away": (Bounds(450, 410, 630, 590),),
            "both": (Bounds(315, 410, 495, 590), Bounds(585, 410, 765, 590)),
        }[scene.crest_role]
        roles = (scene.crest_role,) if scene.crest_role in ("home", "away") else ("home", "away")
        for role, bounds in zip(roles, crest_bounds):
            self._draw_crest(layer, draw, role, bounds, state.primary_progress, opacity=state.opacity)
        headline = self._fit(
            scene,
            "headline" if primary else "supporting",
            scene.headline,
            Bounds(SIDE_SAFE + 74, 630, FRAME_WIDTH - SIDE_SAFE - 74, 990),
            max_size=TYPOGRAPHY.headline if primary else TYPOGRAPHY.supporting,
            min_size=36,
            max_lines=6,
            spacing=20,
        )
        self._draw_centered(
            draw,
            headline,
            COLORS.text_primary,
            opacity=state.opacity * state.secondary_progress,
            dx=state.translate_x,
            dy=state.translate_y + (1 - state.secondary_progress) * 30,
            spacing=20,
        )
        probability_font = self._font(TYPOGRAPHY.probability if primary else 126)
        percentage = f"{state.displayed_percentage}%"
        width = draw.textlength(percentage, font=probability_font)
        draw.text(
            ((FRAME_WIDTH - width) / 2 + state.translate_x, 1060 + state.translate_y),
            percentage,
            font=probability_font,
            fill=_rgba(
                COLORS.accent_primary if primary else COLORS.accent_secondary,
                state.opacity * state.body_progress,
            ),
        )
        metric_font = self._font(TYPOGRAPHY.metric)
        metric_width = draw.textlength(scene.body, font=metric_font)
        draw.text(
            ((FRAME_WIDTH - metric_width) / 2, 1260 + state.translate_y),
            scene.body,
            font=metric_font,
            fill=_rgba(COLORS.text_secondary, state.opacity * state.body_progress),
        )
        bar_left, bar_top, bar_width, bar_height = SIDE_SAFE + 90, 1370, 724, 38
        draw.rounded_rectangle(
            (
                bar_left,
                bar_top + state.translate_y,
                bar_left + bar_width,
                bar_top + bar_height + state.translate_y,
            ),
            radius=19,
            fill=_rgba(COLORS.surface_elevated, state.opacity),
        )
        filled = probability_bar_width(state.probability_progress, bar_width)
        if filled:
            draw.rounded_rectangle(
                (
                    bar_left,
                    bar_top + state.translate_y,
                    bar_left + filled,
                    bar_top + bar_height + state.translate_y,
                ),
                radius=min(19, filled // 2),
                fill=_rgba(COLORS.accent_primary if primary else COLORS.accent_secondary, state.opacity),
            )
        self._draw_ball(draw, state.accent_progress, state.opacity * 0.82)

    def _draw_context_or_cta(self, draw, scene, state, *, cta):
        self._eyebrow(draw, scene, state)
        role = "cta" if cta else "body"
        fitted = self._fit(
            scene,
            role,
            scene.headline,
            Bounds(SIDE_SAFE + 76, 510, FRAME_WIDTH - SIDE_SAFE - 76, 1110),
            max_size=TYPOGRAPHY.cta if cta else 68,
            min_size=34,
            max_lines=7,
            spacing=20,
        )
        self._draw_centered(
            draw,
            fitted,
            COLORS.text_primary,
            opacity=state.opacity * state.secondary_progress,
            dy=state.translate_y + (1 - state.secondary_progress) * 28,
            spacing=20,
        )
        accent_width = round((420 if cta else 260) * state.accent_progress)
        if accent_width:
            left = (FRAME_WIDTH - accent_width) / 2
            draw.rounded_rectangle(
                (left, 1230 + state.translate_y, left + accent_width, 1244 + state.translate_y),
                radius=7,
                fill=_rgba(COLORS.accent_primary, state.opacity),
            )
        if scene.body:
            body = self._fit(
                scene,
                "metric",
                scene.body,
                Bounds(SIDE_SAFE + 90, 1280, FRAME_WIDTH - SIDE_SAFE - 90, 1450),
                max_size=TYPOGRAPHY.body,
                min_size=28,
                max_lines=4,
            )
            self._draw_centered(
                draw,
                body,
                COLORS.text_secondary,
                opacity=state.opacity * state.body_progress,
                dy=state.translate_y,
            )

    def render(self, scene, state, output_path):
        image = self.background.convert("RGBA")
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        self._wordmark(draw)
        self._card(draw, state)

        if scene.scene_type == SceneType.BRAND_INTRO:
            self._draw_brand(draw, scene, state)
        elif scene.scene_type == SceneType.MATCH_TITLE:
            self._draw_match(layer, draw, scene, state)
        elif scene.scene_type == SceneType.PRIMARY_SIGNAL:
            self._draw_signal(layer, draw, scene, state, primary=True)
        elif scene.scene_type == SceneType.SUPPORTING_SIGNAL:
            self._draw_signal(layer, draw, scene, state, primary=False)
        elif scene.scene_type == SceneType.MATCH_CONTEXT:
            self._draw_context_or_cta(draw, scene, state, cta=False)
        elif scene.scene_type == SceneType.CTA:
            self._draw_context_or_cta(draw, scene, state, cta=True)
        else:
            raise ValueError(f"Unsupported scene type {scene.scene_type!r}.")

        footer_font = self._font(TYPOGRAPHY.footer)
        draw.text(
            (SIDE_SAFE, FRAME_HEIGHT - 170),
            "DATA-LED FOOTBALL STORIES",
            font=footer_font,
            fill=_rgba(COLORS.text_secondary, 0.72),
        )
        image = Image.alpha_composite(image, layer).convert("RGB")
        output = Path(output_path)
        image.save(output, format="PNG", optimize=False, compress_level=3)
        return output


def render_scene_frame(scene, output_path, *, state=None, assets=None):
    """Render one standalone scene frame, retained as a small test/debug boundary."""

    if state is None:
        stable_ms = min(scene.duration_ms, 2000)
        state = motion_state(scene, stable_ms)
    return FrameRenderer(assets=assets).render(scene, state, output_path)


def render_timeline_frames(timeline, workspace, *, fps=30, assets=None):
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    renderer = FrameRenderer(assets=assets)
    frames = []
    for frame_index in range(total_frame_count(timeline, fps=fps)):
        timing = frame_time(timeline, frame_index, fps=fps)
        state = motion_state(timing.scene, timing.scene_local_ms)
        output = workspace / f"frame-{frame_index:06d}.png"
        renderer.render(timing.scene, state, output)
        frames.append(output)
    return frames
