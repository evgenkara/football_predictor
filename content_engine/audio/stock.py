"""Fail-closed local stock-music asset manifest and preparation boundary."""

from dataclasses import dataclass
from datetime import date
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
from urllib.parse import urlparse

from content_engine.audio.music import MusicBed, SAMPLE_RATE, analyze_wav
from content_engine.presentation import MusicTheme


SUPPORTED_PROVIDERS = {
    "pixabay": ("pixabay.com", "www.pixabay.com"),
    "mixkit": ("mixkit.co", "www.mixkit.co"),
}
SUPPORTED_FORMATS = {
    "prediction_of_day", "match_preview", "stat_battle", "post_match_recap",
    "weekend_radar",
    "round_in_60",
}
STOCK_MANIFEST_VERSION = "stock-music.v1"
STOCK_PREPARER_VERSION = "ffmpeg-stock-preparer.v1"
FULL_SCALE_HEADROOM_GAIN = 0.95
_SHA256 = re.compile(r"[0-9a-f]{64}")


class StockMusicError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class StockMusicAsset:
    internal_key: str
    title: str
    author: str
    source_provider: str
    source_page_url: str
    license_name: str
    license_url: str
    acquisition_date: str
    local_relative_path: str
    sha256: str
    duration_ms: int
    sample_rate: int
    usage_approved: bool
    intended_formats: tuple[str, ...]
    content_id_registered: bool | None = None

    def __post_init__(self):
        text_fields = (
            self.internal_key, self.title, self.author, self.source_provider,
            self.source_page_url, self.license_name, self.license_url,
            self.acquisition_date, self.local_relative_path, self.sha256,
        )
        if not all(isinstance(value, str) and value.strip() for value in text_fields):
            raise StockMusicError("Stock music metadata fields must be non-empty text.")
        provider = self.source_provider.lower()
        if provider not in SUPPORTED_PROVIDERS:
            raise StockMusicError("Stock music provider must be Pixabay or Mixkit.")
        source = urlparse(self.source_page_url)
        license_page = urlparse(self.license_url)
        if source.scheme != "https" or source.hostname not in SUPPORTED_PROVIDERS[provider]:
            raise StockMusicError("Source page URL must match the declared provider.")
        if license_page.scheme != "https" or license_page.hostname not in SUPPORTED_PROVIDERS[provider]:
            raise StockMusicError("License URL must be an HTTPS page from the declared provider.")
        try:
            date.fromisoformat(self.acquisition_date)
        except ValueError as exc:
            raise StockMusicError("Acquisition date must use YYYY-MM-DD.") from exc
        relative = PurePosixPath(self.local_relative_path)
        if relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() not in {".wav", ".mp3", ".m4a"}:
            raise StockMusicError("Stock music path must be a safe relative audio path.")
        if not _SHA256.fullmatch(self.sha256):
            raise StockMusicError("Stock music SHA-256 must be lowercase hexadecimal.")
        if isinstance(self.duration_ms, bool) or not isinstance(self.duration_ms, int) or self.duration_ms <= 0:
            raise StockMusicError("Stock music duration must be positive milliseconds.")
        if isinstance(self.sample_rate, bool) or not isinstance(self.sample_rate, int) or self.sample_rate <= 0:
            raise StockMusicError("Stock music sample rate must be positive.")
        if not isinstance(self.usage_approved, bool):
            raise StockMusicError("usage_approved must be boolean.")
        if self.content_id_registered is not None and not isinstance(self.content_id_registered, bool):
            raise StockMusicError("content_id_registered must be boolean or null.")
        if not self.intended_formats or any(value not in SUPPORTED_FORMATS for value in self.intended_formats):
            raise StockMusicError("Stock music intended formats are invalid.")


@dataclass(frozen=True, slots=True)
class StockMusicRegistry:
    assets: tuple[StockMusicAsset, ...]

    def __post_init__(self):
        keys = [asset.internal_key for asset in self.assets]
        if len(keys) != len(set(keys)):
            raise StockMusicError("Stock music asset keys must be unique.")
        approved_hashes = [asset.sha256 for asset in self.assets if asset.usage_approved]
        if len(approved_hashes) != len(set(approved_hashes)):
            raise StockMusicError("Approved format slots must not reuse the same stock track.")

    def get_approved(self, theme, *, content_type):
        if not isinstance(theme, MusicTheme):
            raise TypeError("theme must be a MusicTheme.")
        matches = [asset for asset in self.assets if asset.internal_key == theme.asset_key]
        if len(matches) != 1:
            raise StockMusicError(f"Music slot {theme.asset_key!r} is not populated exactly once.")
        asset = matches[0]
        if not asset.usage_approved:
            raise StockMusicError(f"Music asset {asset.internal_key!r} is not usage-approved.")
        if content_type not in asset.intended_formats:
            raise StockMusicError("Music asset is not approved for this content format.")
        return asset


def load_stock_music_registry(manifest_path):
    path = Path(manifest_path).resolve()
    if not path.is_file():
        raise StockMusicError(
            "Approved stock-music manifest is missing; production music cannot fall back."
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StockMusicError("Stock-music manifest is unreadable.") from exc
    if not isinstance(payload, dict) or payload.get("version") != STOCK_MANIFEST_VERSION:
        raise StockMusicError("Stock-music manifest version is unsupported.")
    raw_assets = payload.get("assets")
    if not isinstance(raw_assets, list):
        raise StockMusicError("Stock-music manifest assets must be a list.")
    try:
        assets = tuple(
            StockMusicAsset(
                internal_key=value["internal_key"], title=value["title"],
                author=value["author"], source_provider=value["source_provider"],
                source_page_url=value["source_page_url"], license_name=value["license_name"],
                license_url=value["license_url"], acquisition_date=value["acquisition_date"],
                local_relative_path=value["local_relative_path"], sha256=value["sha256"],
                duration_ms=value["duration_ms"], sample_rate=value["sample_rate"],
                usage_approved=value["usage_approved"],
                intended_formats=tuple(value["intended_formats"]),
                content_id_registered=value.get("content_id_registered"),
            )
            for value in raw_assets
        )
    except (KeyError, TypeError) as exc:
        raise StockMusicError("Stock-music manifest asset metadata is incomplete.") from exc
    return StockMusicRegistry(assets)


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_stock_music_asset(asset, *, asset_root):
    if not isinstance(asset, StockMusicAsset):
        raise TypeError("asset must be a StockMusicAsset.")
    root = Path(asset_root).resolve()
    path = (root / asset.local_relative_path).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise StockMusicError("Approved stock-music file is missing or unsafe.")
    if _sha256(path) != asset.sha256:
        raise StockMusicError("Approved stock-music file SHA-256 does not match its manifest.")
    return path


def _probe_audio(path, *, ffprobe_binary="ffprobe", timeout=30):
    result = subprocess.run(
        [
            ffprobe_binary, "-v", "error", "-show_entries",
            "stream=codec_type,sample_rate:format=duration", "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=False, shell=False, timeout=timeout,
    )
    if result.returncode:
        raise StockMusicError("ffprobe could not read the approved stock-music file.")
    try:
        payload = json.loads(result.stdout)
        stream = next(value for value in payload["streams"] if value.get("codec_type") == "audio")
        return round(float(payload["format"]["duration"]) * 1000), int(stream["sample_rate"])
    except (KeyError, StopIteration, TypeError, ValueError) as exc:
        raise StockMusicError("Approved stock-music metadata is incomplete.") from exc


def validate_stock_music_asset(asset, *, asset_root, ffprobe_binary="ffprobe", timeout=30):
    source = resolve_stock_music_asset(asset, asset_root=asset_root)
    source_duration, source_rate = _probe_audio(
        source, ffprobe_binary=ffprobe_binary, timeout=timeout
    )
    if abs(source_duration - asset.duration_ms) > 20 or source_rate != asset.sample_rate:
        raise StockMusicError("Approved stock-music media metadata does not match its manifest.")
    return source


def prepare_stock_music_bed(
    asset, theme, *, asset_root, duration_ms, output_path,
    ffmpeg_binary="ffmpeg", ffprobe_binary="ffprobe", timeout=120,
):
    if not isinstance(theme, MusicTheme):
        raise TypeError("theme must be a MusicTheme.")
    source = validate_stock_music_asset(
        asset, asset_root=asset_root, ffprobe_binary=ffprobe_binary,
        timeout=min(timeout, 30),
    )
    output = Path(output_path).resolve()
    if output.suffix.lower() != ".wav" or output.exists():
        raise StockMusicError("Prepared stock bed must be a new local WAV path.")
    output.parent.mkdir(parents=True, exist_ok=True)
    duration = duration_ms / 1000
    fade_out_start = max(0.0, duration - theme.fade_out_ms / 1000)
    def prepare(filter_chain):
        return subprocess.run(
            [
            ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-stream_loop", "-1", "-protocol_whitelist", "file", "-i", str(source),
            "-af", filter_chain,
            "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(output),
            ],
            capture_output=True, text=True, check=False, shell=False, timeout=timeout,
        )

    base_filters = (
        f"aresample={SAMPLE_RATE},aformat=sample_fmts=s16:channel_layouts=mono,"
        f"afade=t=in:st=0:d={theme.fade_in_ms / 1000:.3f},"
        f"afade=t=out:st={fade_out_start:.3f}:d={theme.fade_out_ms / 1000:.3f},"
        f"atrim=duration={duration:.3f}"
    )
    result = prepare(base_filters)
    if result.returncode or not output.is_file():
        if output.is_file():
            output.unlink()
        raise StockMusicError("FFmpeg could not prepare the approved stock-music bed.")
    frames, peak, rms = analyze_wav(output)
    if peak >= 1.0:
        output.unlink()
        result = prepare(f"{base_filters},volume={FULL_SCALE_HEADROOM_GAIN:.6f}")
        if result.returncode or not output.is_file():
            if output.is_file():
                output.unlink()
            raise StockMusicError("FFmpeg could not apply stock-music peak headroom.")
        frames, peak, rms = analyze_wav(output)
    actual_duration = round(frames * 1000 / SAMPLE_RATE)
    if actual_duration != duration_ms or rms <= 0 or peak >= 1.0:
        output.unlink()
        raise StockMusicError(
            "Prepared stock-music bed failed media validation "
            f"(duration_ms={actual_duration}, peak={peak:.6f}, rms={rms:.6f})."
        )
    return MusicBed(
        output, theme.key, "approved-stock-asset", STOCK_PREPARER_VERSION,
        None, None, "approved_stock", _sha256(output), actual_duration,
        SAMPLE_RATE, peak, rms, asset,
    )
