"""Pillow rendering of deterministic static scene frames."""

from pathlib import Path
from decimal import Decimal, ROUND_HALF_UP

from PIL import Image, ImageDraw

from content_engine.rendering.design import (
    COLORS,
    CONTENT_BOTTOM,
    CONTENT_TOP,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
)
from content_engine.rendering.layout import Bounds, fit_text, load_font
from content_engine.rendering.models import SceneType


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


def _draw_centered(draw, fitted, color, *, spacing=16):
    font = load_font(fitted.font_size)
    line_height = draw.textbbox((0, 0), "Ag", font=font)[3]
    total_height = len(fitted.lines) * line_height + (len(fitted.lines) - 1) * spacing
    y = fitted.bounds.top + (fitted.bounds.height - total_height) // 2
    for line in fitted.lines:
        width = draw.textlength(line, font=font)
        x = fitted.bounds.left + (fitted.bounds.width - width) / 2
        draw.text((x, y), line, font=font, fill=color)
        y += line_height + spacing


def _wordmark(draw):
    font = load_font(34)
    draw.text((SIDE_SAFE, 92), "MAGICSCORE", font=font, fill=COLORS.accent_primary)
    draw.rounded_rectangle(
        (FRAME_WIDTH - SIDE_SAFE - 74, 96, FRAME_WIDTH - SIDE_SAFE, 112),
        radius=8,
        fill=COLORS.accent_secondary,
    )


def render_scene_frame(scene, output_path):
    output_path = Path(output_path)
    image = Image.new("RGB", (FRAME_WIDTH, FRAME_HEIGHT), COLORS.background)
    draw = ImageDraw.Draw(image)
    _wordmark(draw)

    draw.rounded_rectangle(
        (SIDE_SAFE, CONTENT_TOP, FRAME_WIDTH - SIDE_SAFE, CONTENT_BOTTOM),
        radius=48,
        fill=COLORS.surface,
        outline=COLORS.surface_elevated,
        width=3,
    )
    eyebrow_font = load_font(34)
    eyebrow_width = draw.textlength(scene.eyebrow, font=eyebrow_font)
    draw.text(
        ((FRAME_WIDTH - eyebrow_width) / 2, CONTENT_TOP + 90),
        scene.eyebrow,
        font=eyebrow_font,
        fill=COLORS.accent_primary,
    )

    if scene.scene_type == SceneType.BRAND_INTRO:
        headline_bounds = Bounds(SIDE_SAFE + 70, 520, FRAME_WIDTH - SIDE_SAFE - 70, 900)
        max_size, max_lines = 104, 4
    elif scene.scene_type == SceneType.MATCH_TITLE:
        headline_bounds = Bounds(SIDE_SAFE + 70, 470, FRAME_WIDTH - SIDE_SAFE - 70, 1120)
        max_size, max_lines = 94, 7
    else:
        headline_bounds = Bounds(SIDE_SAFE + 70, 480, FRAME_WIDTH - SIDE_SAFE - 70, 1050)
        max_size, max_lines = 86, 6

    fitted = fit_text(
        draw,
        scene.headline,
        headline_bounds,
        max_size=max_size,
        min_size=42,
        max_lines=max_lines,
        spacing=22,
    )
    _draw_centered(draw, fitted, COLORS.text_primary, spacing=22)

    if scene.probability is not None:
        percentage = f"{probability_percentage(scene.probability)}%"
        percentage_font = load_font(148)
        percentage_width = draw.textlength(percentage, font=percentage_font)
        draw.text(
            ((FRAME_WIDTH - percentage_width) / 2, 1110),
            percentage,
            font=percentage_font,
            fill=COLORS.success,
        )
        bar_left, bar_top, bar_width, bar_height = SIDE_SAFE + 90, 1370, 724, 38
        draw.rounded_rectangle(
            (bar_left, bar_top, bar_left + bar_width, bar_top + bar_height),
            radius=19,
            fill=COLORS.surface_elevated,
        )
        filled = probability_bar_width(scene.probability, bar_width)
        if filled:
            draw.rounded_rectangle(
                (bar_left, bar_top, bar_left + filled, bar_top + bar_height),
                radius=min(19, filled // 2),
                fill=COLORS.accent_primary,
            )
    elif scene.body:
        body_bounds = Bounds(SIDE_SAFE + 80, 1170, FRAME_WIDTH - SIDE_SAFE - 80, 1460)
        body = fit_text(
            draw,
            scene.body,
            body_bounds,
            max_size=42,
            min_size=28,
            max_lines=5,
        )
        _draw_centered(draw, body, COLORS.text_secondary)

    draw.text(
        (SIDE_SAFE, FRAME_HEIGHT - 170),
        "DATA-LED FOOTBALL STORIES",
        font=load_font(25),
        fill=COLORS.text_secondary,
    )
    image.save(output_path, format="PNG", optimize=False, compress_level=9)
    return output_path
