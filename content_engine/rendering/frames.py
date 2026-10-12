"""Deterministic Pillow composition for FC-005 motion frames."""

from decimal import Decimal, ROUND_HALF_UP
import math
from pathlib import Path

from PIL import Image, ImageDraw

from content_engine.assets.models import RenderAssetBundle
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.design import (
    CONTENT_BOTTOM,
    CONTENT_TOP,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
    TACTICAL_DOT_OPACITY,
    TYPOGRAPHY,
)
from content_engine.rendering.layout import Bounds, FontBook, fit_text
from content_engine.rendering.models import SceneType
from content_engine.rendering.motion import (
    Transition,
    ball_position,
    chase_head_position,
    frame_time,
    kinetic_slide_progress,
    motion_state,
    team_lock_offset,
    team_lock_scale,
    total_frame_count,
)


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


def comparison_bar_widths(home_value, away_value, max_width):
    """Scale descriptive side values together; this is never probability semantics."""

    values = (home_value, away_value)
    if (
        isinstance(max_width, bool)
        or not isinstance(max_width, int)
        or max_width <= 0
        or any(
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
            for value in values
        )
    ):
        raise ValueError("Comparison values and width must be finite and non-negative.")
    maximum = max(float(value) for value in values)
    if maximum == 0:
        return 0, 0
    return tuple(round(float(value) / maximum * max_width) for value in values)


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
    x, y = ball_position(
        float(progress),
        (216.0, 1510.0),
        (540.0, 1326.0),
        (864.0, 1510.0),
    )
    return round(x, 3), round(y, 3)


class FrameRenderer:
    """One-render composition cache for backgrounds, fonts, and fitted layout."""

    def __init__(self, assets=None, *, presentation_profile=None):
        if assets is not None and not isinstance(assets, RenderAssetBundle):
            raise TypeError("assets must be a RenderAssetBundle.")
        self.fonts = FontBook()
        self._fits = {}
        self.assets = assets
        self.presentation_profile = presentation_profile or get_presentation_profile("prediction_of_day")
        self.colors = self.presentation_profile.visual
        self.motion_profile = self.presentation_profile.motion
        self._crest_images = {}
        self._crest_variants = {}
        self.background = self._build_background()
        self._ambient_layer = self._build_ambient_layer()
        self._pitch_layer = self._build_pitch_layer()
        self._grid_layer = self._build_grid_layer()
        self._scaled_pitch_layers = {}

    def _build_background(self):
        builders = {
            "neon_data_pitch": self._build_neon_background,
            "stadium_floodlights": self._build_stadium_background,
            "analytical_split_grid": self._build_analytical_background,
            "graphite_scoreboard": self._build_scoreboard_background,
            "weekend_schedule_grid": self._build_weekend_background,
            "broadcast_scoreboard_grid": self._build_broadcast_scoreboard_background,
        }
        return builders[self.presentation_profile.visual.background_style]()

    def _gradient(self):
        image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), self.colors.background)
        draw = ImageDraw.Draw(image)
        bands = 120
        for index in range(bands):
            ratio = index / (bands - 1)
            color = tuple(
                round(self.colors.background[channel] * (1.0 - ratio) + self.colors.background_secondary[channel] * ratio)
                for channel in range(3)
            )
            top = round(index * FRAME_HEIGHT / bands)
            bottom = round((index + 1) * FRAME_HEIGHT / bands)
            draw.rectangle((0, top, FRAME_WIDTH, bottom), fill=color)

        return image, draw

    def _build_neon_background(self):
        image, _draw = self._gradient()
        return image

    def _build_stadium_background(self):
        image, draw = self._gradient()
        horizon = 1370
        draw.rectangle((0, horizon, FRAME_WIDTH, FRAME_HEIGHT), fill=self.colors.background_secondary)
        draw.ellipse((-180, 1180, 1260, 2020), outline=self.colors.line, width=8)
        light = tuple(round(a * 0.86 + b * 0.14) for a, b in zip(self.colors.background, self.colors.glow))
        draw.polygon(((0, 0), (250, 0), (470, 1160), (40, 1450)), fill=light)
        draw.polygon(((830, 0), (1080, 0), (1040, 1450), (610, 1160)), fill=light)
        return image

    def _build_analytical_background(self):
        image, draw = self._gradient()
        draw.rectangle((0, 0, FRAME_WIDTH // 2, FRAME_HEIGHT), fill=self.colors.background)
        draw.rectangle((FRAME_WIDTH // 2, 0, FRAME_WIDTH, FRAME_HEIGHT), fill=self.colors.background_secondary)
        for x in range(0, FRAME_WIDTH, 72):
            draw.line((x, 0, x, FRAME_HEIGHT), fill=self.colors.line, width=1)
        for y in range(0, FRAME_HEIGHT, 72):
            draw.line((0, y, FRAME_WIDTH, y), fill=self.colors.line, width=1)
        draw.line((FRAME_WIDTH // 2, 120, FRAME_WIDTH // 2, 1800), fill=self.colors.primary, width=3)
        return image

    def _build_scoreboard_background(self):
        image, draw = self._gradient()
        for y in range(230, FRAME_HEIGHT, 250):
            draw.rectangle((0, y, FRAME_WIDTH, y + 3), fill=self.colors.line)
        draw.rectangle((0, 1320, FRAME_WIDTH, 1510), fill=self.colors.background)
        draw.rectangle((0, 1320, 18, 1510), fill=self.colors.negative)
        return image

    def _build_weekend_background(self):
        image, draw = self._gradient()
        for x in range(54, FRAME_WIDTH, 108):
            draw.line((x, 170, x, 1770), fill=self.colors.line, width=2)
        for y in range(210, 1770, 120):
            draw.line((38, y, FRAME_WIDTH - 38, y), fill=self.colors.line, width=2)
        for index, label in enumerate(("FRI", "SAT", "SUN")):
            left = 68 + index * 326
            draw.rounded_rectangle(
                (left, 170, left + 270, 250), radius=18,
                fill=self.colors.surface_alt,
            )
            font = self._font(28)
            width = draw.textlength(label, font=font)
            draw.text(
                (left + (270 - width) / 2, 190), label, font=font,
                fill=self.colors.secondary,
            )
        return image

    def _build_broadcast_scoreboard_background(self):
        image, draw = self._gradient()
        for y in range(170, 1780, 96):
            draw.line((42, y, FRAME_WIDTH - 42, y), fill=self.colors.line, width=2)
        for x in (42, 132, 492, 588, 948, 1038):
            draw.line((x, 170, x, 1780), fill=self.colors.line, width=2)
        draw.rectangle((0, 148, FRAME_WIDTH, 178), fill=self.colors.primary)
        draw.rectangle((0, 1748, FRAME_WIDTH, 1780), fill=self.colors.secondary)
        for index in range(8):
            left = 52 + index * 130
            draw.rectangle(
                (left, 1810, left + 82, 1820),
                fill=self.colors.primary if index % 2 == 0 else self.colors.secondary,
            )
        return image

    def _build_ambient_layer(self):
        layer = Image.new("RGBA", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        intensity = self.motion_profile.light_intensity
        draw.ellipse((-310, 220, 410, 940), fill=_rgba(self.colors.accent_primary, 0.045 * intensity))
        draw.ellipse((720, 960, 1380, 1650), fill=_rgba(self.colors.accent_secondary, 0.045 * intensity))
        if self.presentation_profile.visual.background_style == "stadium_floodlights":
            draw.polygon(((60, 150), (260, 150), (510, 1510), (160, 1510)), fill=_rgba(self.colors.glow, 0.055 * intensity))
            draw.polygon(((820, 150), (1020, 150), (920, 1510), (570, 1510)), fill=_rgba(self.colors.glow, 0.055 * intensity))
        elif self.presentation_profile.visual.background_style == "graphite_scoreboard":
            draw.ellipse((220, 620, 860, 1260), outline=_rgba(self.colors.negative, 0.11), width=7)
        elif self.presentation_profile.visual.background_style == "broadcast_scoreboard_grid":
            draw.rectangle(
                (70, 320, 1010, 390),
                fill=_rgba(self.colors.primary, 0.08 * intensity),
            )
        return layer

    def _build_pitch_layer(self):
        layer = Image.new("RGBA", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        # Low-contrast procedural pitch motif, always behind readable content.
        motif = _rgba(self.colors.grid, self.motion_profile.pitch_opacity)
        draw.rounded_rectangle(
            (PITCH_BOUNDS.left, PITCH_BOUNDS.top, PITCH_BOUNDS.right, PITCH_BOUNDS.bottom),
            radius=72,
            outline=motif,
            width=4,
        )
        draw.line((44, 960, FRAME_WIDTH - 44, 960), fill=motif, width=4)
        draw.ellipse((350, 770, 730, 1150), outline=motif, width=4)
        draw.ellipse((531, 951, 549, 969), fill=_rgba(self.colors.football_green, self.motion_profile.pitch_opacity))
        # Penalty areas and goals make the field read as football at a glance.
        draw.rounded_rectangle((285, 174, 795, 420), radius=20, outline=motif, width=4)
        draw.rectangle((405, 174, 675, 268), outline=motif, width=4)
        draw.arc((430, 330, 650, 550), 15, 165, fill=motif, width=4)
        draw.rounded_rectangle((285, 1500, 795, 1746), radius=20, outline=motif, width=4)
        draw.rectangle((405, 1652, 675, 1746), outline=motif, width=4)
        draw.arc((430, 1370, 650, 1590), 195, 345, fill=motif, width=4)
        draw.arc((24, 154, 170, 300), 0, 90, fill=motif, width=3)
        draw.arc((910, 154, 1056, 300), 90, 180, fill=motif, width=3)
        return layer

    def _build_grid_layer(self):
        layer = Image.new("RGBA", (FRAME_WIDTH, FRAME_HEIGHT), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer)
        for x in range(148, FRAME_WIDTH, 196):
            draw.line((x, 174, x, 1746), fill=_rgba(self.colors.grid, self.motion_profile.grid_opacity), width=1)
        for y in range(306, 1746, 164):
            draw.line((44, y, FRAME_WIDTH - 44, y), fill=_rgba(self.colors.grid, self.motion_profile.grid_opacity), width=1)
        return layer

    def _scaled_pitch_layer(self, camera_scale):
        key = round(float(camera_scale), 3)
        if key not in self._scaled_pitch_layers:
            width = round(FRAME_WIDTH * key)
            height = round(FRAME_HEIGHT * key)
            resized = self._pitch_layer.resize((width, height), Image.Resampling.BILINEAR)
            left = (width - FRAME_WIDTH) // 2
            top = (height - FRAME_HEIGHT) // 2
            self._scaled_pitch_layers[key] = resized.crop(
                (left, top, left + FRAME_WIDTH, top + FRAME_HEIGHT)
            )
        return self._scaled_pitch_layers[key]

    def _compose_background(self, state):
        image = self.background.convert("RGBA")
        effects = state.effects
        image.alpha_composite(
            self._ambient_layer,
            (round(effects.background_offset[0]), round(effects.background_offset[1])),
        )
        image.alpha_composite(
            self._scaled_pitch_layer(effects.camera_scale),
            (round(effects.background_offset[0] * 0.62), round(effects.background_offset[1] * 0.62)),
        )
        image.alpha_composite(
            self._grid_layer,
            (round(effects.grid_offset[0]), round(effects.grid_offset[1])),
        )
        draw = ImageDraw.Draw(image)
        points = []
        for dot in effects.tactical_dots:
            x = PITCH_BOUNDS.left + dot.x * PITCH_BOUNDS.width + effects.grid_offset[0]
            y = PITCH_BOUNDS.top + dot.y * PITCH_BOUNDS.height + effects.grid_offset[1]
            points.append((x, y))
        if len(points) > 1:
            draw.line(points, fill=_rgba(self.colors.accent_primary, TACTICAL_DOT_OPACITY * 0.32), width=2)
        for (x, y), dot in zip(points, effects.tactical_dots):
            radius = 5 + 2 * dot.pulse
            draw.ellipse(
                (x - radius, y - radius, x + radius, y + radius),
                fill=_rgba(self.colors.accent_primary, TACTICAL_DOT_OPACITY * dot.pulse),
                outline=_rgba(self.colors.highlight, TACTICAL_DOT_OPACITY * 0.55),
                width=1,
            )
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

    def _team_crest_source(self, team_id):
        if self.assets is None:
            return None
        key = f"team:{team_id}"
        if key not in self._crest_images:
            assets = dict(self.assets.team_crests)
            asset = assets.get(team_id)
            if asset is None:
                raise ValueError("Multi-match crest bundle is incomplete.")
            with Image.open(asset.path) as source:
                source.load()
                self._crest_images[key] = source.convert("RGBA")
        return self._crest_images[key]

    def _draw_team_crest(
        self, layer, draw, team_id, bounds, progress, effects, *, opacity=1.0
    ):
        source = self._team_crest_source(team_id)
        if source is None:
            return
        progress = max(0.0, min(1.0, float(progress)))
        scale = 0.86 + 0.14 * progress
        inset_x = round(bounds.width * (1 - scale) / 2)
        inset_y = round(bounds.height * (1 - scale) / 2)
        target = Bounds(
            bounds.left + inset_x,
            bounds.top + inset_y + round((1 - progress) * 20),
            bounds.right - inset_x,
            bounds.bottom - inset_y + round((1 - progress) * 20),
        )
        draw.rounded_rectangle(
            (target.left - 12, target.top - 12, target.right + 12, target.bottom + 12),
            radius=26,
            fill=_rgba(self.colors.surface_alt, opacity * progress * 0.95),
            outline=_rgba(self.colors.line, opacity * progress),
            width=2,
        )
        size = contained_size(source.size, target)
        variant_key = (f"team:{team_id}", size)
        if variant_key not in self._crest_variants:
            self._crest_variants[variant_key] = source.resize(
                size, Image.Resampling.LANCZOS
            )
        crest = self._crest_variants[variant_key].copy()
        crest.putalpha(
            crest.getchannel("A").point(
                lambda value: round(value * opacity * progress)
            )
        )
        layer.alpha_composite(
            crest,
            (
                target.left + (target.width - size[0]) // 2,
                target.top + (target.height - size[1]) // 2,
            ),
        )

    def _draw_crest(
        self,
        layer,
        draw,
        role,
        bounds,
        progress,
        effects,
        *,
        opacity=1.0,
        lock_in=False,
        entry_dx=0.0,
    ):
        source = self._crest_source(role)

        if source is None:
            return

        progress = max(
            0.0,
            min(
                1.0,
                float(progress),
            ),
        )

        if lock_in:
            scale = (
                team_lock_scale(progress)
                * effects.crest_scale
            )

            entrance_x = team_lock_offset(
                progress,
                entry_dx,
            )
        else:
            scale = (
                0.88
                + 0.12 * progress
            ) * effects.crest_scale

            entrance_x = 0.0

        offset_x, offset_y = effects.crest_offset

        offset_x += entrance_x

        target = Bounds(
            bounds.left
            + round(
                bounds.width
                * (1 - scale)
                / 2
                + offset_x
            ),
            bounds.top
            + round(
                bounds.height
                * (1 - scale)
                / 2
                + (1 - progress) * 18
                + offset_y
            ),
            bounds.right
            - round(
                bounds.width
                * (1 - scale)
                / 2
                - offset_x
            ),
            bounds.bottom
            - round(
                bounds.height
                * (1 - scale)
                / 2
                - offset_y
            )
            + round(
                (1 - progress) * 18
            ),
        )
        glow = 0.24 + (effects.crest_scale - 1.0) * 8.0
        draw.ellipse(
            (target.left - 22, target.top - 22, target.right + 22, target.bottom + 22),
            fill=_rgba(self.colors.surface_elevated, opacity * progress * 0.82),
            outline=_rgba(self.colors.highlight, opacity * progress * glow),
            width=3,
        )
        size = contained_size(source.size, target)
        variant_key = (role, size)
        if variant_key not in self._crest_variants:
            self._crest_variants[variant_key] = source.resize(size, Image.Resampling.LANCZOS)
        crest = self._crest_variants[variant_key].copy()
        alpha = crest.getchannel("A").point(lambda value: round(value * opacity * progress))
        crest.putalpha(alpha)
        position = (
            target.left + (target.width - size[0]) // 2,
            target.top + (target.height - size[1]) // 2,
        )
        layer.alpha_composite(crest, position)

    def _draw_ball(self, draw, state):
        x, y = state.effects.ball_position
        opacity = state.opacity * state.effects.ball_opacity
        if opacity <= 0:
            return
        radius = 28
        trail = _rgba(self.colors.accent_primary, opacity * 0.32)
        draw.line((x - 150, y + 24, x, y), fill=trail, width=5)
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=_rgba(self.colors.highlight, opacity))
        points = tuple(
            (
                x + 10 * math.cos(-math.pi / 2 + index * 2 * math.pi / 5),
                y + 10 * math.sin(-math.pi / 2 + index * 2 * math.pi / 5),
            )
            for index in range(5)
        )
        draw.polygon(points, fill=_rgba(self.colors.background, opacity))
        for px, py in points:
            draw.line((px, py, x + (px - x) * 2.1, y + (py - y) * 2.1), fill=_rgba(self.colors.background, opacity), width=3)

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
        draw.text((SIDE_SAFE, 92), "MAGICSCORE", font=font, fill=_rgba(self.colors.accent_primary, 0.92))
        draw.rounded_rectangle(
            (FRAME_WIDTH - SIDE_SAFE - 74, 98, FRAME_WIDTH - SIDE_SAFE, 112),
            radius=7,
            fill=_rgba(self.colors.accent_secondary, 0.9),
        )

    def _card_box(self, state):
        opacity = state.opacity
        dy = state.translate_y + state.effects.surface_offset[1]
        dx = state.translate_x + state.effects.surface_offset[0]
        inset = round((1.0 - state.scale) * 80)
        return (
            SIDE_SAFE + inset + dx,
            CONTENT_TOP + inset + dy,
            FRAME_WIDTH - SIDE_SAFE - inset + dx,
            CONTENT_BOTTOM - inset + dy,
        )

    def _card(self, draw, state):
        opacity = state.opacity
        box = self._card_box(state)
        shadow = (box[0] + 12, box[1] + 18, box[2] + 12, box[3] + 18)
        style = self.presentation_profile.visual.surface_style
        radius = 48 if style == "glass" else 30 if style == "stadium" else 12
        draw.rounded_rectangle(shadow, radius=radius, fill=_rgba(self.colors.shadow, opacity * 0.45))
        draw.rounded_rectangle(box, radius=radius, fill=_rgba(self.colors.surface, opacity * (0.94 if style == "frosted" else 0.97)), outline=_rgba(self.colors.surface_elevated, opacity), width=3)
        if style == "stadium":
            draw.polygon(((box[0], box[1]), (box[0] + 190, box[1]), (box[0], box[1] + 190)), fill=_rgba(self.colors.primary, opacity * 0.13))
        elif style == "frosted":
            draw.line((box[0], box[1] + 180, box[2], box[1] + 180), fill=_rgba(self.colors.line, opacity * 0.75), width=2)
            draw.line((FRAME_WIDTH / 2, box[1] + 180, FRAME_WIDTH / 2, box[3]), fill=_rgba(self.colors.line, opacity * 0.65), width=2)
        elif style == "scoreboard":
            draw.rectangle((box[0], box[1], box[0] + 14, box[3]), fill=_rgba(self.colors.negative, opacity * 0.82))
            draw.line((box[0] + 36, box[1] + 190, box[2] - 24, box[1] + 190), fill=_rgba(self.colors.line, opacity), width=3)
        elif style == "broadcast":
            draw.rectangle((box[0], box[1], box[2], box[1] + 14), fill=_rgba(self.colors.primary, opacity * 0.92))
            draw.rectangle((box[0], box[3] - 10, box[2], box[3]), fill=_rgba(self.colors.secondary, opacity * 0.82))
            draw.line((box[0] + 28, box[1] + 178, box[2] - 28, box[1] + 178), fill=_rgba(self.colors.line, opacity), width=3)

    def _trace_border(self, draw, box, progress, opacity):
        left, top, right, bottom = box
        segments = (
            ((left + 48, top), (right - 48, top)),
            ((right, top + 48), (right, bottom - 48)),
            ((right - 48, bottom), (left + 48, bottom)),
            ((left, bottom - 48), (left, top + 48)),
        )
        available = max(0.0, min(1.0, progress)) * len(segments)
        for index, (start, end) in enumerate(segments):
            amount = max(0.0, min(1.0, available - index))
            if amount <= 0:
                continue
            target = (
                start[0] + (end[0] - start[0]) * amount,
                start[1] + (end[1] - start[1]) * amount,
            )
            draw.line((*start, *target), fill=_rgba(self.colors.accent_primary, opacity * 0.62), width=4)

    def _draw_card_effects(self, draw, state):
        box = self._card_box(state)
        self._trace_border(draw, box, state.effects.accent_progress, state.opacity)
        sweep = state.effects.light_sweep_progress
        if 0.0 < sweep < 1.0:
            center = box[0] - 100 + (box[2] - box[0] + 200) * sweep
            draw.polygon(
                (
                    (center - 70, box[1] + 6),
                    (center - 12, box[1] + 6),
                    (center + 70, box[3] - 6),
                    (center + 12, box[3] - 6),
                ),
                fill=_rgba(self.colors.highlight, state.opacity * 0.075),
            )

    def _draw_transition(self, draw, state):
        entering = state.effects.transition_in_progress
        exiting = state.effects.transition_out_progress
        activity = entering if entering < 1.0 else exiting
        if activity <= 0.0 or (entering >= 1.0 and exiting <= 0.0):
            return
        opacity = state.opacity if exiting <= 0 else max(0.15, 1.0 - exiting)
        if state.transition == Transition.PITCH_LINE_WIPE:
            width = FRAME_WIDTH * activity
            draw.line((0, 960, width, 960), fill=_rgba(self.colors.football_green, opacity * 0.72), width=5)
        elif state.transition == Transition.SURFACE_SLIDE:
            height = (CONTENT_BOTTOM - CONTENT_TOP) * activity
            draw.line(
                (SIDE_SAFE + 16, CONTENT_TOP, SIDE_SAFE + 16, CONTENT_TOP + height),
                fill=_rgba(self.colors.accent_secondary, opacity * 0.68),
                width=5,
            )
        else:
            width = (FRAME_WIDTH - 2 * SIDE_SAFE) * activity
            draw.line(
                (SIDE_SAFE, CONTENT_TOP + 28, SIDE_SAFE + width, CONTENT_TOP + 28),
                fill=_rgba(self.colors.accent_primary, opacity * 0.76),
                width=6,
            )

    def _eyebrow(self, draw, scene, state, text=None):
        label = text or scene.eyebrow
        progress = state.primary_progress
        text_x, text_y = state.effects.text_offset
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
            self.colors.accent_primary,
            opacity=state.opacity * progress,
            dx=state.translate_x + text_x,
            dy=state.translate_y + text_y + (1 - progress) * 18,
            spacing=8,
        )

    def _draw_brand(self, draw, scene, state):
        progress = state.primary_progress
        text_x, text_y = state.effects.text_offset
        brand_font = self._font(TYPOGRAPHY.brand)
        wordmark = "MAGICSCORE"
        width = draw.textlength(wordmark, font=brand_font)
        draw.text(
            ((FRAME_WIDTH - width) / 2 + text_x, 600 + state.translate_y + text_y + (1 - progress) * 34),
            wordmark,
            font=brand_font,
            fill=_rgba(self.colors.text_primary, state.opacity * progress),
        )
        line_width = round(520 * state.accent_progress)
        if line_width:
            left = (FRAME_WIDTH - line_width) / 2
            draw.rounded_rectangle(
                (left, 758 + state.translate_y + text_y, left + line_width, 770 + state.translate_y + text_y),
                radius=6,
                fill=_rgba(self.colors.accent_primary, state.opacity),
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
            self.colors.text_secondary,
            opacity=state.opacity * state.body_progress,
            dx=text_x,
            dy=state.translate_y + text_y + (1 - state.body_progress) * 20,
            spacing=14,
        )
        self._draw_ball(draw, state)

    def _draw_match(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        text_x, text_y = state.effects.text_offset
        parts = scene.headline.splitlines()
        home = parts[0] if parts else scene.headline
        away = parts[-1] if len(parts) > 1 else ""
        home_crest, away_crest = match_crest_placements()
        self._draw_crest(
            layer,
            draw,
            "home",
            home_crest,
            state.primary_progress,
            state.effects,
            opacity=state.opacity,
            lock_in=True,
            entry_dx=-84,
        )

        self._draw_crest(
            layer,
            draw,
            "away",
            away_crest,
            state.secondary_progress,
            state.effects,
            opacity=state.opacity,
            lock_in=True,
            entry_dx=84,
        )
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
            color = self.colors.text_secondary if role == "versus" else self.colors.text_primary
            direction = (
                -1
                if role == "home"
                else 1
            )

            kinetic = kinetic_slide_progress(
                progress
            )

            travel = (
                56
                if role != "versus"
                else 26
            )

            self._draw_centered(
                draw,
                fitted,
                color,
                opacity=(
                    state.opacity
                    * progress
                ),
                dx=(
                    state.translate_x
                    + text_x
                    + direction
                    * (1 - kinetic)
                    * travel
                ),
                dy=(
                    state.translate_y
                    + text_y
                    + (1 - kinetic) * 8
                ),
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
            self.colors.text_secondary,
            opacity=state.opacity * state.accent_progress,
            dx=text_x,
            dy=state.translate_y + text_y + (1 - state.accent_progress) * 16,
        )

    def _draw_signal(self, layer, draw, scene, state, *, primary):
        self._eyebrow(draw, scene, state)
        text_x, text_y = state.effects.text_offset
        crest_bounds = {
            "home": (Bounds(450, 410, 630, 590),),
            "away": (Bounds(450, 410, 630, 590),),
            "both": (Bounds(315, 410, 495, 590), Bounds(585, 410, 765, 590)),
        }[scene.crest_role]
        roles = (scene.crest_role,) if scene.crest_role in ("home", "away") else ("home", "away")
        for role, bounds in zip(roles, crest_bounds):
            self._draw_crest(
                layer, draw, role, bounds, state.primary_progress, state.effects, opacity=state.opacity
            )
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
        signal_text_progress = (
            kinetic_slide_progress(
                state.secondary_progress
            )
        )

        self._draw_centered(
            draw,
            headline,
            self.colors.text_primary,
            opacity=(
                state.opacity
                * state.secondary_progress
            ),
            dx=(
                state.translate_x
                + text_x
                + (1 - signal_text_progress)
                * 46
            ),
            dy=(
                state.translate_y
                + text_y
                + (1 - signal_text_progress)
                * 14
            ),
            spacing=20,
        )
        probability_font = self._font(TYPOGRAPHY.probability if primary else 126)
        percentage = f"{state.displayed_percentage}%"
        width = draw.textlength(percentage, font=probability_font)
        draw.text(
            ((FRAME_WIDTH - width) / 2 + state.translate_x + text_x, 1060 + state.translate_y + text_y),
            percentage,
            font=probability_font,
            fill=_rgba(
                self.colors.accent_primary if primary else self.colors.accent_secondary,
                state.opacity * state.body_progress,
            ),
        )
        metric_font = self._font(TYPOGRAPHY.metric)
        metric_width = draw.textlength(scene.body, font=metric_font)
        draw.text(
            ((FRAME_WIDTH - metric_width) / 2 + text_x, 1260 + state.translate_y + text_y),
            scene.body,
            font=metric_font,
            fill=_rgba(self.colors.text_secondary, state.opacity * state.body_progress),
        )
        bar_left, bar_top, bar_width, bar_height = SIDE_SAFE + 90, 1370, 724, 38
        draw.rounded_rectangle(
            (
                bar_left,
                bar_top + state.translate_y + text_y,
                bar_left + bar_width,
                bar_top + bar_height + state.translate_y + text_y,
            ),
            radius=19,
            fill=_rgba(self.colors.surface_elevated, state.opacity),
        )
        filled = probability_bar_width(
            state.probability_progress,
            bar_width,
        )

        if filled:
            bar_color = (
                self.colors.accent_primary
                if primary
                else self.colors.accent_secondary
            )

            draw.rounded_rectangle(
                (
                    bar_left,
                    bar_top
                    + state.translate_y
                    + text_y,
                    bar_left + filled,
                    bar_top
                    + bar_height
                    + state.translate_y
                    + text_y,
                ),
                radius=min(
                    19,
                    filled // 2,
                ),
                fill=_rgba(
                    bar_color,
                    state.opacity,
                ),
            )

            # Moving analytical chase-head.
            #
            # It exists only while the bar is being built,
            # then disappears completely in the final readable
            # state.
            if (
                0.02
                < state.probability_progress
                < 0.995
            ):
                chase = chase_head_position(
                    state.probability_progress
                )

                head_x = (
                    bar_left
                    + round(
                        filled
                        * chase
                    )
                )

                head_width = 34

                left = max(
                    bar_left,
                    head_x - head_width,
                )

                right = min(
                    bar_left + filled,
                    head_x + 6,
                )

                if right > left:
                    draw.rounded_rectangle(
                        (
                            left,
                            bar_top
                            + state.translate_y
                            + text_y
                            - 3,
                            right,
                            bar_top
                            + bar_height
                            + state.translate_y
                            + text_y
                            + 3,
                        ),
                        radius=12,
                        fill=_rgba(
                            self.colors.text_primary,
                            state.opacity * 0.72,
                        ),
                    )

        self._draw_ball(
            draw,
            state,
        )

    def _draw_stat_comparison(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        text_x, text_y = state.effects.text_offset
        self._draw_crest(
            layer, draw, "home", Bounds(180, 430, 360, 610),
            state.primary_progress, state.effects, opacity=state.opacity,
        )
        self._draw_crest(
            layer, draw, "away", Bounds(720, 430, 900, 610),
            state.secondary_progress, state.effects, opacity=state.opacity,
        )
        headline = self._fit(
            scene,
            "stat-headline",
            scene.headline,
            Bounds(SIDE_SAFE + 70, 650, FRAME_WIDTH - SIDE_SAFE - 70, 820),
            max_size=62,
            min_size=32,
            max_lines=3,
        )
        self._draw_centered(
            draw, headline, self.colors.text_primary,
            opacity=state.opacity * state.secondary_progress,
            dx=text_x, dy=state.translate_y + text_y,
        )
        unit = "%" if scene.value_unit == "percent" else ""
        home_text = f"{scene.home_value:g}{unit}"
        away_text = f"{scene.away_value:g}{unit}"
        value_font = self._font(104)
        draw.text(
            (174 + text_x, 890 + state.translate_y + text_y),
            home_text,
            font=value_font,
            fill=_rgba(self.colors.accent_primary, state.opacity * state.body_progress),
        )
        away_width = draw.textlength(away_text, font=value_font)
        draw.text(
            (906 - away_width + text_x, 890 + state.translate_y + text_y),
            away_text,
            font=value_font,
            fill=_rgba(self.colors.accent_secondary, state.opacity * state.body_progress),
        )
        home_width, away_width = comparison_bar_widths(
            scene.home_value, scene.away_value, 660
        )
        progress = state.accent_progress
        y_positions = (1115, 1260)
        for index, (value_width, y, color) in enumerate((
            (home_width, y_positions[0], self.colors.home_side),
            (away_width, y_positions[1], self.colors.away_side),
        )):
            draw.rounded_rectangle(
                (210, y, 870, y + 42),
                radius=21,
                fill=_rgba(self.colors.surface_elevated, state.opacity),
            )
            width = round(value_width * progress)
            if width:
                left = 210 if index == 0 else 870 - width
                draw.rounded_rectangle(
                    (left, y, left + width, y + 42),
                    radius=min(21, max(1, width // 2)),
                    fill=_rgba(color, state.opacity),
                )
        note = "LOWER IS DESCRIPTIVE" if scene.lower_is_better else "RECENT FORM VALUE"
        note_font = self._font(TYPOGRAPHY.metric)
        note_width = draw.textlength(note, font=note_font)
        draw.text(
            ((FRAME_WIDTH - note_width) / 2 + text_x, 1405 + state.translate_y + text_y),
            note,
            font=note_font,
            fill=_rgba(self.colors.text_secondary, state.opacity * state.body_progress),
        )

    def _draw_final_score(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        text_x, text_y = state.effects.text_offset
        self._draw_crest(
            layer, draw, "home", Bounds(155, 430, 385, 660),
            state.primary_progress, state.effects, opacity=state.opacity,
        )
        self._draw_crest(
            layer, draw, "away", Bounds(695, 430, 925, 660),
            state.secondary_progress, state.effects, opacity=state.opacity,
        )
        parts = scene.headline.splitlines()
        score_text = parts[1] if len(parts) >= 3 else scene.headline
        score_font = self._font(176)
        score_width = draw.textlength(score_text, font=score_font)
        draw.text(
            ((FRAME_WIDTH - score_width) / 2 + text_x, 710 + state.translate_y + text_y),
            score_text,
            font=score_font,
            fill=_rgba(self.colors.text_primary, state.opacity * state.body_progress),
        )
        teams = "\n".join((parts[0], parts[-1])) if len(parts) >= 3 else scene.headline
        fitted = self._fit(
            scene, "final-teams", teams,
            Bounds(SIDE_SAFE + 100, 1000, FRAME_WIDTH - SIDE_SAFE - 100, 1270),
            max_size=58, min_size=30, max_lines=4, spacing=32,
        )
        self._draw_centered(
            draw, fitted, self.colors.text_secondary,
            opacity=state.opacity * state.secondary_progress,
            dx=text_x, dy=state.translate_y + text_y, spacing=32,
        )

    def _draw_review_signal(self, layer, draw, scene, state):
        self._draw_signal(layer, draw, scene, state, primary=False)
        correct = scene.outcome_status == "correct"
        label = "✓  CORRECT" if correct else "✕  INCORRECT"
        color = self.colors.success if correct else self.colors.error
        font = self._font(48)
        width = draw.textlength(label, font=font)
        text_x, text_y = state.effects.text_offset
        draw.rounded_rectangle(
            (
                (FRAME_WIDTH - width) / 2 - 34 + text_x,
                1470 + state.translate_y + text_y,
                (FRAME_WIDTH + width) / 2 + 34 + text_x,
                1546 + state.translate_y + text_y,
            ),
            radius=28,
            fill=_rgba(color, state.opacity * 0.16),
            outline=_rgba(color, state.opacity * 0.78),
            width=3,
        )
        draw.text(
            ((FRAME_WIDTH - width) / 2 + text_x, 1480 + state.translate_y + text_y),
            label,
            font=font,
            fill=_rgba(color, state.opacity * state.body_progress),
        )

    def _draw_context_or_cta(self, draw, scene, state, *, cta):
        self._eyebrow(draw, scene, state)
        text_x, text_y = state.effects.text_offset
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
            self.colors.text_primary,
            opacity=state.opacity * state.secondary_progress,
            dx=text_x,
            dy=state.translate_y + text_y + (1 - state.secondary_progress) * 28,
            spacing=20,
        )
        accent_width = round((420 if cta else 260) * state.accent_progress)
        if accent_width:
            left = (FRAME_WIDTH - accent_width) / 2
            draw.rounded_rectangle(
                (left, 1230 + state.translate_y + text_y, left + accent_width, 1244 + state.translate_y + text_y),
                radius=7,
                fill=_rgba(self.colors.accent_primary, state.opacity),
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
                self.colors.text_secondary,
                opacity=state.opacity * state.body_progress,
                dx=text_x,
                dy=state.translate_y + text_y,
            )

    def _draw_weekend_intro(self, draw, scene, state):
        self._eyebrow(draw, scene, state)
        for index in range(3):
            y = 480 + index * 310 + round((1 - state.primary_progress) * 60)
            inset = index * 34
            draw.rounded_rectangle(
                (SIDE_SAFE + 80 + inset, y, FRAME_WIDTH - SIDE_SAFE - 80 - inset, y + 230),
                radius=24,
                fill=_rgba(self.colors.surface_alt, state.opacity * (0.42 + index * 0.12)),
                outline=_rgba(self.colors.line, state.opacity * 0.8),
                width=3,
            )
        headline = self._fit(
            scene, "weekend-intro", scene.headline,
            Bounds(SIDE_SAFE + 130, 570, FRAME_WIDTH - SIDE_SAFE - 130, 1120),
            max_size=106, min_size=48, max_lines=3, spacing=24,
        )
        self._draw_centered(
            draw, headline, self.colors.text_primary,
            opacity=state.opacity * state.secondary_progress,
            dy=state.translate_y,
            spacing=24,
        )
        footer = self._fit(
            scene, "weekend-days", scene.body,
            Bounds(SIDE_SAFE + 170, 1260, FRAME_WIDTH - SIDE_SAFE - 170, 1390),
            max_size=40, min_size=28, max_lines=1,
        )
        self._draw_centered(
            draw, footer, self.colors.secondary,
            opacity=state.opacity * state.body_progress,
        )

    def _draw_weekend_fixture(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        rank = scene.rank
        rank_color = self.colors.accent if rank == 1 else self.colors.primary
        # Recurring ticket strips create one continuous countdown rather than
        # five isolated prediction layouts.
        for index in range(3):
            offset = (2 - index) * 24 + round((1 - state.primary_progress) * 70)
            draw.rounded_rectangle(
                (SIDE_SAFE + 62 + offset, 350 - offset, FRAME_WIDTH - SIDE_SAFE - 62 + offset, 1450 - offset),
                radius=28,
                fill=_rgba(self.colors.surface_alt, state.opacity * (0.22 + index * 0.13)),
                outline=_rgba(self.colors.line, state.opacity * 0.52),
                width=2,
            )
        rank_font = self._font(164 if rank == 1 else 142)
        rank_text = f"#{rank}"
        draw.text(
            (SIDE_SAFE + 92, 330 + state.translate_y),
            rank_text,
            font=rank_font,
            fill=_rgba(rank_color, state.opacity * state.primary_progress),
        )
        if rank == 1:
            draw.rounded_rectangle(
                (FRAME_WIDTH - SIDE_SAFE - 315, 380, FRAME_WIDTH - SIDE_SAFE - 85, 438),
                radius=18,
                fill=_rgba(self.colors.accent, state.opacity * state.accent_progress),
            )
            label_font = self._font(25)
            draw.text(
                (FRAME_WIDTH - SIDE_SAFE - 274, 394), "TOP FIXTURE",
                font=label_font, fill=_rgba(self.colors.background, state.opacity),
            )
        crest_top = 625
        self._draw_team_crest(
            layer, draw, scene.home_team_id, Bounds(142, crest_top, 362, crest_top + 220),
            state.secondary_progress, state.effects, opacity=state.opacity,
        )
        self._draw_team_crest(
            layer, draw, scene.away_team_id, Bounds(718, crest_top, 938, crest_top + 220),
            state.secondary_progress, state.effects, opacity=state.opacity,
        )
        home, away = scene.headline.splitlines()
        for role, name, bounds in (
            ("weekend-home", home, Bounds(92, 875, 465, 1050)),
            ("weekend-away", away, Bounds(615, 875, 988, 1050)),
        ):
            fitted = self._fit(
                scene, role, name, bounds,
                max_size=52, min_size=27, max_lines=3, spacing=9,
            )
            self._draw_centered(
                draw, fitted, self.colors.text_primary,
                opacity=state.opacity * state.body_progress, spacing=9,
            )
        vs_font = self._font(31)
        draw.text(
            (520, 918), "VS", font=vs_font,
            fill=_rgba(self.colors.text_secondary, state.opacity * state.body_progress),
        )
        kickoff = self._fit(
            scene, "weekend-kickoff", scene.body,
            Bounds(SIDE_SAFE + 140, 1090, FRAME_WIDTH - SIDE_SAFE - 140, 1190),
            max_size=38, min_size=26, max_lines=2,
        )
        self._draw_centered(
            draw, kickoff, self.colors.secondary,
            opacity=state.opacity * state.accent_progress,
        )
        if scene.signal_label is not None:
            signal = f"{scene.signal_label}  •  {probability_percentage(scene.probability)}%"
            draw.rounded_rectangle(
                (SIDE_SAFE + 150, 1250, FRAME_WIDTH - SIDE_SAFE - 150, 1350),
                radius=28,
                fill=_rgba(rank_color, state.opacity * 0.18),
                outline=_rgba(rank_color, state.opacity * 0.82),
                width=3,
            )
            fitted = self._fit(
                scene, "weekend-signal", signal,
                Bounds(SIDE_SAFE + 175, 1260, FRAME_WIDTH - SIDE_SAFE - 175, 1340),
                max_size=33, min_size=23, max_lines=2, spacing=7,
            )
            self._draw_centered(
                draw, fitted, self.colors.text_primary,
                opacity=state.opacity * state.body_progress, spacing=7,
            )

    def _draw_round_title(self, draw, scene, state):
        self._eyebrow(draw, scene, state)
        round_font = self._font(236)
        round_text = str(scene.round_number)
        width = draw.textlength(round_text, font=round_font)
        draw.text(
            ((FRAME_WIDTH - width) / 2, 390 + state.translate_y),
            round_text,
            font=round_font,
            fill=_rgba(self.colors.secondary, state.opacity * state.primary_progress),
        )
        label_font = self._font(42)
        label = "ROUND"
        label_width = draw.textlength(label, font=label_font)
        draw.text(
            ((FRAME_WIDTH - label_width) / 2, 690 + state.translate_y),
            label,
            font=label_font,
            fill=_rgba(self.colors.primary, state.opacity * state.secondary_progress),
        )
        tournament = self._fit(
            scene,
            "round-tournament",
            scene.headline,
            Bounds(150, 830, 930, 1080),
            max_size=72,
            min_size=34,
            max_lines=3,
            spacing=14,
        )
        self._draw_centered(
            draw,
            tournament,
            self.colors.text_primary,
            opacity=state.opacity * state.body_progress,
        )
        season = self._fit(
            scene,
            "round-season",
            scene.body,
            Bounds(220, 1120, 860, 1230),
            max_size=38,
            min_size=26,
            max_lines=1,
        )
        self._draw_centered(
            draw,
            season,
            self.colors.text_secondary,
            opacity=state.opacity * state.accent_progress,
        )

    def _draw_round_numbers(self, draw, scene, state):
        self._eyebrow(draw, scene, state)
        goals_font = self._font(188)
        goals = str(scene.total_goals)
        goals_width = draw.textlength(goals, font=goals_font)
        draw.text(
            ((FRAME_WIDTH - goals_width) / 2, 390 + state.translate_y),
            goals,
            font=goals_font,
            fill=_rgba(self.colors.text_primary, state.opacity * state.primary_progress),
        )
        label_font = self._font(48)
        label = "TOTAL GOALS"
        label_width = draw.textlength(label, font=label_font)
        draw.text(
            ((FRAME_WIDTH - label_width) / 2, 650 + state.translate_y),
            label,
            font=label_font,
            fill=_rgba(self.colors.secondary, state.opacity * state.secondary_progress),
        )
        values = (
            ("HOME", scene.home_wins, self.colors.primary),
            ("AWAY", scene.away_wins, self.colors.secondary),
            ("DRAWS", scene.draws, self.colors.text_primary),
        )
        for index, (name, value, color) in enumerate(values):
            left = 126 + index * 286
            right = left + 254
            draw.rounded_rectangle(
                (left, 900, right, 1190),
                radius=12,
                fill=_rgba(self.colors.surface_alt, state.opacity * 0.95),
                outline=_rgba(color, state.opacity * state.accent_progress),
                width=3,
            )
            value_font = self._font(98)
            value_text = str(value)
            value_width = draw.textlength(value_text, font=value_font)
            draw.text(
                (left + (254 - value_width) / 2, 940),
                value_text,
                font=value_font,
                fill=_rgba(color, state.opacity * state.body_progress),
            )
            name_font = self._font(28)
            name_width = draw.textlength(name, font=name_font)
            draw.text(
                (left + (254 - name_width) / 2, 1090),
                name,
                font=name_font,
                fill=_rgba(self.colors.text_secondary, state.opacity * state.body_progress),
            )

    def _draw_round_results(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        for index, result in enumerate(scene.result_rows):
            row_progress = max(0.0, min(1.0, state.body_progress * 2.2 - index * 0.16))
            top = 410 + index * 222 + round((1.0 - row_progress) * 42)
            bottom = top + 188
            draw.rectangle(
                (118, top, 962, bottom),
                fill=_rgba(self.colors.surface_alt, state.opacity * row_progress * 0.96),
                outline=_rgba(self.colors.line, state.opacity * row_progress),
                width=2,
            )
            draw.rectangle(
                (118, top, 128, bottom),
                fill=_rgba(
                    self.colors.primary if index % 2 == 0 else self.colors.secondary,
                    state.opacity * row_progress,
                ),
            )
            self._draw_team_crest(
                layer,
                draw,
                result.home_team_id,
                Bounds(144, top + 34, 256, bottom - 34),
                row_progress,
                state.effects,
                opacity=state.opacity,
            )
            self._draw_team_crest(
                layer,
                draw,
                result.away_team_id,
                Bounds(824, top + 34, 936, bottom - 34),
                row_progress,
                state.effects,
                opacity=state.opacity,
            )
            for role, name, bounds in (
                (f"round-home-{result.match_id}", result.home_team, Bounds(270, top + 22, 462, bottom - 22)),
                (f"round-away-{result.match_id}", result.away_team, Bounds(618, top + 22, 810, bottom - 22)),
            ):
                fitted = self._fit(
                    scene,
                    role,
                    name,
                    bounds,
                    max_size=34,
                    min_size=18,
                    max_lines=3,
                    spacing=5,
                )
                self._draw_centered(
                    draw,
                    fitted,
                    self.colors.text_primary,
                    opacity=state.opacity * row_progress,
                    spacing=5,
                )
            score = f"{result.home_score}–{result.away_score}"
            score_font = self._font(48)
            score_width = draw.textlength(score, font=score_font)
            draw.text(
                ((FRAME_WIDTH - score_width) / 2, top + 59),
                score,
                font=score_font,
                fill=_rgba(self.colors.secondary, state.opacity * row_progress),
            )
        page_font = self._font(25)
        page_width = draw.textlength(scene.body, font=page_font)
        draw.text(
            ((FRAME_WIDTH - page_width) / 2, 1530),
            scene.body,
            font=page_font,
            fill=_rgba(self.colors.text_secondary, state.opacity * state.accent_progress),
        )

    def _draw_round_highlight(self, layer, draw, scene, state):
        self._eyebrow(draw, scene, state)
        result = scene.result_rows[0]
        self._draw_team_crest(
            layer,
            draw,
            result.home_team_id,
            Bounds(152, 430, 372, 650),
            state.primary_progress,
            state.effects,
            opacity=state.opacity,
        )
        self._draw_team_crest(
            layer,
            draw,
            result.away_team_id,
            Bounds(708, 430, 928, 650),
            state.secondary_progress,
            state.effects,
            opacity=state.opacity,
        )
        score = f"{result.home_score}–{result.away_score}"
        score_font = self._font(154)
        score_width = draw.textlength(score, font=score_font)
        draw.text(
            ((FRAME_WIDTH - score_width) / 2, 690 + state.translate_y),
            score,
            font=score_font,
            fill=_rgba(self.colors.secondary, state.opacity * state.body_progress),
        )
        for role, name, bounds in (
            ("highlight-home", result.home_team, Bounds(122, 950, 488, 1160)),
            ("highlight-away", result.away_team, Bounds(592, 950, 958, 1160)),
        ):
            fitted = self._fit(
                scene,
                role,
                name,
                bounds,
                max_size=48,
                min_size=25,
                max_lines=3,
                spacing=8,
            )
            self._draw_centered(
                draw,
                fitted,
                self.colors.text_primary,
                opacity=state.opacity * state.body_progress,
                spacing=8,
            )
        metric_font = self._font(34)
        metric_width = draw.textlength(scene.body, font=metric_font)
        draw.text(
            ((FRAME_WIDTH - metric_width) / 2, 1280),
            scene.body,
            font=metric_font,
            fill=_rgba(self.colors.primary, state.opacity * state.accent_progress),
        )

    def _draw_round_summary(self, draw, scene, state):
        self._eyebrow(draw, scene, state)
        headline = self._fit(
            scene,
            "round-summary-headline",
            scene.headline,
            Bounds(130, 460, 950, 700),
            max_size=66,
            min_size=34,
            max_lines=3,
            spacing=12,
        )
        self._draw_centered(
            draw,
            headline,
            self.colors.text_primary,
            opacity=state.opacity * state.primary_progress,
            spacing=12,
        )
        rows = [
            ("PERSISTED MEMBERS", scene.persisted_member_count),
            ("RESULTS", scene.result_match_count),
        ]
        for label, value in (
            ("POSTPONED", scene.postponed_count),
            ("CANCELLED", scene.cancelled_count),
            ("ABANDONED", scene.abandoned_count),
        ):
            if value:
                rows.append((label, value))
        for index, (label, value) in enumerate(rows):
            top = 790 + index * 150
            draw.rectangle(
                (188, top, 892, top + 112),
                fill=_rgba(self.colors.surface_alt, state.opacity * state.secondary_progress),
                outline=_rgba(self.colors.line, state.opacity * state.secondary_progress),
                width=2,
            )
            label_font = self._font(29)
            value_font = self._font(55)
            draw.text(
                (224, top + 36),
                label,
                font=label_font,
                fill=_rgba(self.colors.text_secondary, state.opacity * state.body_progress),
            )
            value_text = str(value)
            value_width = draw.textlength(value_text, font=value_font)
            draw.text(
                (850 - value_width, top + 20),
                value_text,
                font=value_font,
                fill=_rgba(self.colors.secondary, state.opacity * state.body_progress),
            )

    def render(self, scene, state, output_path):
        image = self._compose_background(state)
        surface_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        surface_draw = ImageDraw.Draw(surface_layer)
        self._wordmark(surface_draw)
        self._card(surface_draw, state)

        effects_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        effects_draw = ImageDraw.Draw(effects_layer)
        self._draw_card_effects(effects_draw, state)
        self._draw_transition(effects_draw, state)

        content_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(content_layer)

        if scene.scene_type == SceneType.BRAND_INTRO:
            self._draw_brand(draw, scene, state)
        elif scene.scene_type == SceneType.MATCH_TITLE:
            self._draw_match(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.PRIMARY_SIGNAL:
            self._draw_signal(content_layer, draw, scene, state, primary=True)
        elif scene.scene_type == SceneType.SUPPORTING_SIGNAL:
            self._draw_signal(content_layer, draw, scene, state, primary=False)
        elif scene.scene_type == SceneType.MATCH_CONTEXT:
            self._draw_context_or_cta(draw, scene, state, cta=False)
        elif scene.scene_type == SceneType.STAT_COMPARISON:
            self._draw_stat_comparison(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.FINAL_SCORE:
            self._draw_final_score(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.REVIEW_SIGNAL:
            self._draw_review_signal(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.WEEKEND_INTRO:
            self._draw_weekend_intro(draw, scene, state)
        elif scene.scene_type == SceneType.WEEKEND_FIXTURE:
            self._draw_weekend_fixture(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.ROUND_TITLE:
            self._draw_round_title(draw, scene, state)
        elif scene.scene_type == SceneType.ROUND_NUMBERS:
            self._draw_round_numbers(draw, scene, state)
        elif scene.scene_type == SceneType.ROUND_RESULTS:
            self._draw_round_results(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.ROUND_HIGHLIGHT:
            self._draw_round_highlight(content_layer, draw, scene, state)
        elif scene.scene_type == SceneType.ROUND_SUMMARY:
            self._draw_round_summary(draw, scene, state)
        elif scene.scene_type == SceneType.CTA:
            self._draw_context_or_cta(draw, scene, state, cta=True)
        else:
            raise ValueError(f"Unsupported scene type {scene.scene_type!r}.")

        footer_font = self._font(TYPOGRAPHY.footer)
        draw.text(
            (SIDE_SAFE, FRAME_HEIGHT - 170),
            "DATA-LED FOOTBALL STORIES",
            font=footer_font,
            fill=_rgba(self.colors.text_secondary, 0.72),
        )
        image = Image.alpha_composite(image, surface_layer)
        image = Image.alpha_composite(image, effects_layer)
        image = Image.alpha_composite(image, content_layer).convert("RGB")
        output = Path(output_path)
        image.save(output, format="PNG", optimize=False, compress_level=3)
        return output


def render_scene_frame(scene, output_path, *, state=None, assets=None, presentation_profile=None):
    """Render one standalone scene frame, retained as a small test/debug boundary."""

    if state is None:
        stable_ms = min(scene.duration_ms, 2000)
        state = motion_state(scene, stable_ms)
    return FrameRenderer(assets=assets, presentation_profile=presentation_profile).render(scene, state, output_path)


def render_timeline_frames(timeline, workspace, *, fps=30, assets=None, presentation_profile=None):
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    renderer = FrameRenderer(assets=assets, presentation_profile=presentation_profile)
    frames = []
    for frame_index in range(total_frame_count(timeline, fps=fps)):
        timing = frame_time(timeline, frame_index, fps=fps)
        state = motion_state(
            timing.scene,
            timing.scene_local_ms,
            motion_profile=renderer.motion_profile,
        )
        output = workspace / f"frame-{frame_index:06d}.png"
        renderer.render(timing.scene, state, output)
        frames.append(output)
    return frames
