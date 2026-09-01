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


def probe_video(path, *, ffprobe_binary="ffprobe", timeout=30):
    media = _local_file(path, suffix=".mp4")
    result = _run(
        [
            ffprobe_binary,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=codec_name,width,height,avg_frame_rate:format=duration",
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
        stream = payload["streams"][0]
        duration = float(payload["format"]["duration"])
        fps = float(Fraction(stream["avg_frame_rate"]))
        metadata = VideoMetadata(
            width=int(stream["width"]),
            height=int(stream["height"]),
            fps=fps,
            duration_ms=round(duration * 1000),
            codec=str(stream["codec_name"]),
        )
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise MediaToolError("ffprobe returned incomplete video metadata.") from exc
    if metadata.duration_ms <= 0:
        raise MediaToolError("Rendered video duration must be positive.")
    return metadata
