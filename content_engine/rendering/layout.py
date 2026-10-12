"""Deterministic typography measurement, wrapping, and safe-area fitting."""

from dataclasses import dataclass
from pathlib import Path

from PIL import ImageFont

from content_engine.rendering.design import (
    BOTTOM_SAFE,
    FRAME_HEIGHT,
    FRAME_WIDTH,
    SIDE_SAFE,
    TOP_SAFE,
)


FONT_CANDIDATES = (
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/ubuntu/UbuntuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
)


@dataclass(frozen=True, slots=True)
class Bounds:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top


@dataclass(frozen=True, slots=True)
class FittedText:
    lines: tuple[str, ...]
    font_size: int
    bounds: Bounds


SAFE_BOUNDS = Bounds(SIDE_SAFE, TOP_SAFE, FRAME_WIDTH - SIDE_SAFE, FRAME_HEIGHT - BOTTOM_SAFE)


def font_path():
    for candidate in FONT_CANDIDATES:
        if candidate.is_file():
            return candidate
    raise RuntimeError("No supported local sans-serif font is available.")


def load_font(size):
    return ImageFont.truetype(str(font_path()), size=size)


class FontBook:
    """Render-call-local font cache; no mutable state crosses render attempts."""

    def __init__(self):
        self._path = font_path()
        self._fonts = {}

    def load(self, size):
        if size not in self._fonts:
            self._fonts[size] = ImageFont.truetype(str(self._path), size=size)
        return self._fonts[size]


def _split_long_word(draw, word, font, max_width):
    parts = []
    current = ""
    for character in word:
        candidate = current + character
        if current and draw.textlength(candidate, font=font) > max_width:
            parts.append(current)
            current = character
        else:
            current = candidate
    if current:
        parts.append(current)
    return parts


def wrap_text(draw, text, font, max_width):
    lines = []
    for paragraph in text.splitlines() or [""]:
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            pieces = (
                _split_long_word(draw, word, font, max_width)
                if draw.textlength(word, font=font) > max_width
                else [word]
            )
            for piece in pieces:
                candidate = f"{current} {piece}".strip()
                if current and draw.textlength(candidate, font=font) > max_width:
                    lines.append(current)
                    current = piece
                else:
                    current = candidate
        if current:
            lines.append(current)
    return tuple(lines)


def fit_text(
    draw,
    text,
    bounds,
    *,
    max_size,
    min_size,
    max_lines,
    spacing=16,
    font_loader=load_font,
):
    for size in range(max_size, min_size - 1, -2):
        font = font_loader(size)
        lines = wrap_text(draw, text, font, bounds.width)
        if len(lines) > max_lines:
            continue
        line_height = draw.textbbox((0, 0), "Ag", font=font)[3]
        height = len(lines) * line_height + max(0, len(lines) - 1) * spacing
        if height <= bounds.height:
            return FittedText(lines=lines, font_size=size, bounds=bounds)
    raise ValueError("Text cannot fit within the configured bounds.")
