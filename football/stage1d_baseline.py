"""Recover/verify the real Stage 1D reference without rendering or source rewrites.

A previously uploaded September MP4 is the immutable approval baseline.
The Python source remains a separate workstation artifact until recovered.
"""

import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess


REFERENCE_MP4_SHA256 = "c24b0b0df9c10e92f10ca687ee771ce4b65318576d4848f31b9d6871f06c79b4"
REFERENCE_MP4_BYTES = 1_269_230
REFERENCE_WIDTH = 1080
REFERENCE_HEIGHT = 1920
REFERENCE_DURATION = 17.5
REFERENCE_FPS = 30
SOURCE_FILENAME = "video_motion_stage1d_living_hold.py"
REQUIRED_FUNCTIONS = frozenset({
    "render_frame", "hold_cycle", "draw_specular_card_glint",
    "draw_bar_glint", "draw_corner_shimmer", "draw_living_hold_effects",
})


def _digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for data in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(data)
    return h.hexdigest()


def verify_reference_mp4(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size != REFERENCE_MP4_BYTES:
        raise ValueError("Not the approved September Stage 1D MP4 (size mismatch).")
    if _digest(path) != REFERENCE_MP4_SHA256:
        raise ValueError("Not the approved September Stage 1D MP4 (SHA-256 mismatch).")
    try:
        done = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries",
            "stream=codec_type,codec_name,width,height,r_frame_rate:format=duration",
            "-of", "json", str(path),
        ], capture_output=True, text=True, check=False, timeout=20)
        payload = json.loads(done.stdout) if done.returncode == 0 else {}
        stream = next(
            item for item in payload.get("streams", [])
            if item.get("codec_type") == "video"
        )
        if (
            stream.get("codec_name") != "h264"
            or (stream.get("width"), stream.get("height")) !=
            (REFERENCE_WIDTH, REFERENCE_HEIGHT)
            or stream.get("r_frame_rate") != "30/1"
            or abs(float(payload["format"]["duration"]) - REFERENCE_DURATION) > 0.01
        ):
            raise ValueError("Stage 1D video encoding differs from the approved reference.")
        if any(item.get("codec_type") == "audio" for item in payload.get("streams", [])):
            raise ValueError("Original Stage 1D approval baseline was silent.")
    except (OSError, KeyError, StopIteration, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("Could not verify Stage 1D video stream metadata.") from exc
    return {
        "sha256": REFERENCE_MP4_SHA256,
        "width": REFERENCE_WIDTH,
        "height": REFERENCE_HEIGHT,
        "fps": REFERENCE_FPS,
        "duration_seconds": REFERENCE_DURATION,
        "audio": False,
    }


def inspect_original_source(path):
    path = Path(path)
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 1_500_000:
        raise ValueError("Missing, symbolic or oversized Stage 1D source.")
    raw = path.read_bytes()
    if b"\x00" in raw:
        raise ValueError("Stage 1D source is not plain Python text.")
    tree = ast.parse(raw, filename=str(path))
    names = {item.name for item in tree.body if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))}
    missing = REQUIRED_FUNCTIONS - names
    if missing:
        raise ValueError("Stage 1D source functions missing: " + ", ".join(sorted(missing)))
    if b"MOTION_DURATION" not in raw or b"FINAL_HOLD_DURATION" not in raw:
        raise ValueError("Stage 1D 12.5-second motion / 5-second living hold contract not found.")
    return {"source_sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw),
            "source_functions_verified": sorted(REQUIRED_FUNCTIONS)}


def recover_source(original, *, destination):
    """Copy only after checks; never execute, patch, or overwrite source."""
    info = inspect_original_source(original)
    dest = Path(destination).resolve()
    if dest.exists():
        if dest.is_file() and _digest(dest) == info["source_sha256"]:
            return dict(info, recovered_path=str(dest), disposition="already_verified")
        raise ValueError("Destination already exists with different bytes; refusing overwrite.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    source = Path(original).resolve()
    if dest == source or source.is_relative_to(dest.parent):
        raise ValueError("Source and destination must be in separate locations.")
    shutil.copyfile(source, dest)
    if _digest(dest) != info["source_sha256"]:
        dest.unlink(missing_ok=True)
        raise ValueError("Stage 1D source copy corrupted.")
    return dict(info, recovered_path=str(dest), disposition="copied_without_modification")
