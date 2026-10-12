"""Local raster validation and deterministic PNG normalization."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.parse import urlparse

from PIL import Image, UnidentifiedImageError


NORMALIZED_CANVAS_SIZE = 512
MAX_SOURCE_DIMENSION = 8192
MAX_SOURCE_PIXELS = 40_000_000
SUPPORTED_FORMATS = frozenset({"PNG", "JPEG", "WEBP"})


class CrestImageError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class NormalizedCrest:
    png_bytes: bytes
    width: int
    height: int
    artwork_bounds: tuple[int, int, int, int]


def validate_local_source_path(source_path):
    if not isinstance(source_path, (str, Path)):
        raise CrestImageError("Crest source must be a local filesystem path.")
    raw = str(source_path)
    parsed = urlparse(raw)
    if parsed.scheme or raw.lower().startswith(("data:", "http:", "https:", "ftp:")):
        raise CrestImageError("Remote crest sources are not supported.")
    path = Path(source_path)
    if not path.is_file():
        raise CrestImageError("Crest source must be an existing local file.")
    return path


def normalize_crest_image(source_path):
    path = validate_local_source_path(source_path)
    try:
        with Image.open(path) as probe:
            if probe.format not in SUPPORTED_FORMATS:
                raise CrestImageError("Crest must be a PNG, JPEG, or WebP raster image.")
            width, height = probe.size
            if width <= 0 or height <= 0:
                raise CrestImageError("Crest dimensions must be positive.")
            if (
                width > MAX_SOURCE_DIMENSION
                or height > MAX_SOURCE_DIMENSION
                or width * height > MAX_SOURCE_PIXELS
            ):
                raise CrestImageError("Crest dimensions exceed the safe raster limit.")
            probe.verify()
        with Image.open(path) as image:
            image.load()
            rgba = image.convert("RGBA")
    except (CrestImageError, Image.DecompressionBombError):
        raise
    except (Image.DecompressionBombWarning, UnidentifiedImageError, OSError, ValueError) as exc:
        raise CrestImageError("Crest source is not a readable safe raster image.") from exc

    rgba.thumbnail(
        (NORMALIZED_CANVAS_SIZE, NORMALIZED_CANVAS_SIZE),
        resample=Image.Resampling.LANCZOS,
        reducing_gap=3.0,
    )
    canvas = Image.new(
        "RGBA",
        (NORMALIZED_CANVAS_SIZE, NORMALIZED_CANVAS_SIZE),
        (0, 0, 0, 0),
    )
    left = (NORMALIZED_CANVAS_SIZE - rgba.width) // 2
    top = (NORMALIZED_CANVAS_SIZE - rgba.height) // 2
    canvas.alpha_composite(rgba, (left, top))
    buffer = BytesIO()
    canvas.save(buffer, format="PNG", optimize=False, compress_level=9)
    return NormalizedCrest(
        png_bytes=buffer.getvalue(),
        width=NORMALIZED_CANVAS_SIZE,
        height=NORMALIZED_CANVAS_SIZE,
        artwork_bounds=(left, top, left + rgba.width, top + rgba.height),
    )
