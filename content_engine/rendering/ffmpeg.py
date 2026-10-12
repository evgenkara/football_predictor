"""The only subprocess boundary for local FFmpeg and ffprobe execution."""

import json
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import subprocess


class MediaToolError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class VideoMetadata:
    width: int
    height: int
    fps: float
    duration_ms: int
    codec: str
    audio_stream_count: int = 0
    pixel_format: str = ""
    audio_codec: str = ""
    audio_sample_rate: int | None = None
    audio_channels: int | None = None


def _local_file(path, *, suffix=None, must_exist=True):
    raw = str(path).lower()
    if "://" in raw:
        raise MediaToolError("Media inputs must be local files.")
    path = Path(path)
    if suffix and path.suffix.lower() != suffix:
        raise MediaToolError(f"Media file must use the {suffix} extension.")
    if must_exist and not path.is_file():
        raise MediaToolError("Media input file does not exist.")
    return path.resolve()


def _run(args, *, timeout, cwd=None):
    try:
        return subprocess.run(
            list(args),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaToolError("Media tool timed out.") from exc
    except OSError as exc:
        raise MediaToolError("Media tool is unavailable.") from exc


def encode_scenes(scene_files, durations_ms, output_path, *, ffmpeg_binary="ffmpeg", fps=30, timeout=120):
    if not scene_files or len(scene_files) != len(durations_ms):
        raise MediaToolError("Scene files and durations must be non-empty and aligned.")
    files = [_local_file(path, suffix=".png") for path in scene_files]
    if any(not isinstance(value, int) or isinstance(value, bool) or value <= 0 for value in durations_ms):
        raise MediaToolError("Scene durations must be positive integer milliseconds.")
    output = _local_file(output_path, suffix=".mp4", must_exist=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise MediaToolError("Refusing to overwrite an existing artifact.")
    workspace = files[0].parent
    if any(path.parent != workspace for path in files):
        raise MediaToolError("All scene files must share one controlled workspace.")

    args = [ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin"]
    for path, duration_ms in zip(files, durations_ms):
        if "'" in path.name or "\n" in path.name or "\r" in path.name:
            raise MediaToolError("Unsafe scene filename.")
        args.extend(
            [
                "-loop",
                "1",
                "-framerate",
                str(fps),
                "-t",
                f"{duration_ms / 1000:.3f}",
                "-protocol_whitelist",
                "file",
                "-i",
                path.name,
            ]
        )
    inputs = "".join(f"[{index}:v]" for index in range(len(files)))
    args.extend(
        [
            "-filter_complex",
            f"{inputs}concat=n={len(files)}:v=1:a=0[outv]",
            "-map",
            "[outv]",
            "-an",
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )

    result = _run(
        args,
        timeout=timeout,
        cwd=workspace,
    )
    if result.returncode:
        detail = (result.stderr or "").strip().splitlines()
        suffix = f" ({detail[-1][:300]})" if detail else ""
        raise MediaToolError(f"FFmpeg failed with exit code {result.returncode}{suffix}.")
    if not output.is_file() or output.stat().st_size == 0:
        raise MediaToolError("FFmpeg did not create a non-empty artifact.")
    return output


def encode_frame_sequence(
    frame_files,
    output_path,
    *,
    ffmpeg_binary="ffmpeg",
    fps=30,
    timeout=120,
):
    """Encode one exact, consecutive PNG frame sequence without a duplicated hold frame."""

    if not frame_files:
        raise MediaToolError("Frame sequence must be non-empty.")
    if not isinstance(fps, int) or isinstance(fps, bool) or fps <= 0:
        raise MediaToolError("Frame rate must be a positive integer.")
    files = [_local_file(path, suffix=".png") for path in frame_files]
    workspace = files[0].parent
    if any(path.parent != workspace for path in files):
        raise MediaToolError("All frame files must share one controlled workspace.")
    expected_names = [f"frame-{index:06d}.png" for index in range(len(files))]
    if [path.name for path in files] != expected_names:
        raise MediaToolError("Frame files must be a consecutive controlled sequence.")

    output = _local_file(output_path, suffix=".mp4", must_exist=False)
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise MediaToolError("Refusing to overwrite an existing artifact.")

    result = _run(
        [
            ffmpeg_binary,
            "-hide_banner",
            "-loglevel",
            "error",
            "-nostdin",
            "-protocol_whitelist",
            "file",
            "-framerate",
            str(fps),
            "-start_number",
            "0",
            "-i",
            "frame-%06d.png",
            "-frames:v",
            str(len(files)),
            "-an",
            "-r",
            str(fps),
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            str(output),
        ],
        timeout=timeout,
        cwd=workspace,
    )
    if result.returncode:
        detail = (result.stderr or "").strip().splitlines()
        suffix = f" ({detail[-1][:300]})" if detail else ""
        raise MediaToolError(f"FFmpeg failed with exit code {result.returncode}{suffix}.")
    if not output.is_file() or output.stat().st_size == 0:
        raise MediaToolError("FFmpeg did not create a non-empty artifact.")
    return output


def probe_video(path, *, ffprobe_binary="ffprobe", timeout=30):
    media = _local_file(path, suffix=".mp4")
    result = _run(
        [
            ffprobe_binary,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,avg_frame_rate,pix_fmt,sample_rate,channels:format=duration",
            "-of",
            "json",
            str(media),
        ],
        timeout=timeout,
    )
    if result.returncode:
        raise MediaToolError("ffprobe could not read the rendered artifact.")
    try:
        payload = json.loads(result.stdout)
        streams = payload["streams"]
        stream = next(stream for stream in streams if stream.get("codec_type") == "video")
        duration = float(payload["format"]["duration"])
        fps = float(Fraction(stream["avg_frame_rate"]))
        audio_streams = [candidate for candidate in streams if candidate.get("codec_type") == "audio"]
        audio_stream = audio_streams[0] if len(audio_streams) == 1 else {}
        metadata = VideoMetadata(
            width=int(stream["width"]),
            height=int(stream["height"]),
            fps=fps,
            duration_ms=round(duration * 1000),
            codec=str(stream["codec_name"]),
            audio_stream_count=sum(
                candidate.get("codec_type") == "audio" for candidate in streams
            ),
            pixel_format=str(stream.get("pix_fmt", "")),
            audio_codec=str(audio_stream.get("codec_name", "")),
            audio_sample_rate=(
                int(audio_stream["sample_rate"]) if audio_stream.get("sample_rate") else None
            ),
            audio_channels=(
                int(audio_stream["channels"]) if audio_stream.get("channels") else None
            ),
        )
    except (KeyError, IndexError, StopIteration, TypeError, ValueError, ZeroDivisionError) as exc:
        raise MediaToolError("ffprobe returned incomplete video metadata.") from exc
    if metadata.duration_ms <= 0:
        raise MediaToolError("Rendered video duration must be positive.")
    return metadata
