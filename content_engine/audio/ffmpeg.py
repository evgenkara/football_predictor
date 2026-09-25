"""Controlled local FFmpeg operations for FC-006 audio and caption muxing."""

from pathlib import Path
import subprocess


class AudioMediaError(Exception):
    pass


def _local_file(path, *, suffix, must_exist=True):
    raw = str(path).lower()
    if "://" in raw:
        raise AudioMediaError("Media inputs must be local files.")
    resolved = Path(path).resolve()
    if resolved.suffix.lower() != suffix:
        raise AudioMediaError(f"Media file must use {suffix}.")
    if must_exist and not resolved.is_file():
        raise AudioMediaError("Media input file does not exist.")
    return resolved


def _run(args, *, timeout, cwd=None):
    try:
        result = subprocess.run(
            list(args), cwd=cwd, capture_output=True, text=True, timeout=timeout,
            check=False, shell=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AudioMediaError("Local media command failed or timed out.") from exc
    if result.returncode:
        detail = (result.stderr or "").strip().splitlines()
        suffix = f" ({detail[-1][:300]})" if detail else ""
        raise AudioMediaError(f"FFmpeg failed with exit code {result.returncode}{suffix}.")
    return result


def assemble_audio_timeline(
    cue_files,
    cues,
    output_path,
    *,
    timeline_duration_ms,
    ffmpeg_binary="ffmpeg",
    timeout=120,
):
    if not cue_files or len(cue_files) != len(cues):
        raise AudioMediaError("Cue files and narration cues must be non-empty and aligned.")
    inputs = [_local_file(path, suffix=".wav") for path in cue_files]
    output = _local_file(output_path, suffix=".wav", must_exist=False)
    if output.exists():
        raise AudioMediaError("Refusing to overwrite an existing audio artifact.")
    output.parent.mkdir(parents=True, exist_ok=True)
    args = [ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin"]
    for path in inputs:
        args.extend(["-protocol_whitelist", "file", "-i", str(path)])
    filters = []
    labels = []
    for index, cue in enumerate(cues):
        label = f"a{index}"
        filters.append(
            f"[{index}:a]aresample=48000,aformat=sample_fmts=s16:channel_layouts=mono,"
            f"adelay={cue.start_ms}:all=1[{label}]"
        )
        labels.append(f"[{label}]")
    duration = f"{timeline_duration_ms / 1000:.3f}"
    filters.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=longest:normalize=0,"
        f"apad,atrim=duration={duration},loudnorm=I=-16:TP=-3:LRA=7,"
        f"alimiter=limit=0.707946:level=false[outa]"
    )
    args.extend(
        [
            "-filter_complex", ";".join(filters), "-map", "[outa]", "-ar", "48000",
            "-ac", "1", "-c:a", "pcm_s16le", str(output),
        ]
    )
    _run(args, timeout=timeout)
    if not output.is_file() or output.stat().st_size == 0:
        raise AudioMediaError("FFmpeg did not create the audio timeline.")
    return output


def mux_burned_captions(
    source_video,
    audio_file,
    caption_file,
    output_path,
    *,
    timeline_duration_ms,
    fps=30,
    ffmpeg_binary="ffmpeg",
    timeout=180,
):
    video = _local_file(source_video, suffix=".mp4")
    audio = _local_file(audio_file, suffix=".wav")
    captions = _local_file(caption_file, suffix=".ass")
    output = _local_file(output_path, suffix=".mp4", must_exist=False)
    if output.exists():
        raise AudioMediaError("Refusing to overwrite an existing final artifact.")
    output.parent.mkdir(parents=True, exist_ok=True)
    frames = round(timeline_duration_ms * fps / 1000)
    _run(
        [
            ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin",
            "-protocol_whitelist", "file", "-i", str(video),
            "-protocol_whitelist", "file", "-i", str(audio),
            "-vf", f"ass={captions.name}",
            "-map", "0:v:0", "-map", "1:a:0", "-frames:v", str(frames),
            "-r", str(fps), "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "48000", "-ac", "1",
            "-movflags", "+faststart", str(output),
        ],
        timeout=timeout,
        cwd=captions.parent,
    )
    if not output.is_file() or output.stat().st_size == 0:
        raise AudioMediaError("FFmpeg did not create the final audiovisual artifact.")
    return output
