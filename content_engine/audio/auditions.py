"""Ignored FC-006B voice-profile auditions for human listening."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from content_engine.audio.models import NeuralVoiceConfig
from content_engine.audio.narration import pronunciation_text
from content_engine.audio.profiles import AUDITION_TEXT, CHATTERBOX_AUDITION_PROFILES
from content_engine.audio.tts import ChatterboxTtsBackend, TtsError, validate_wav


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_audition_wav(
    path, *, playback_tempo=0.88, ffmpeg_binary="ffmpeg", timeout=120
):
    """Match final-render loudness policy before a human compares profiles."""

    source = Path(path).resolve()
    if "://" in str(path).lower() or source.suffix.lower() != ".wav" or not source.is_file():
        raise TtsError("Voice audition must be an existing local WAV file.")
    if not 0.85 <= playback_tempo <= 1.00:
        raise TtsError("Voice audition playback tempo is outside the approved range.")
    temporary_handle = tempfile.NamedTemporaryFile(
        suffix=".wav", prefix="audition-normalized-", dir=source.parent, delete=False
    )
    temporary = Path(temporary_handle.name)
    temporary_handle.close()
    try:
        result = subprocess.run(
            [
                ffmpeg_binary, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-protocol_whitelist", "file", "-i", str(source),
                "-filter:a",
                f"atempo={playback_tempo:.6f},loudnorm=I=-16:TP=-3:LRA=7,"
                "alimiter=limit=0.707946:level=false",
                "-ar", "48000", "-ac", "1", "-c:a", "pcm_s16le", str(temporary),
            ],
            capture_output=True, text=True, timeout=timeout, check=False, shell=False,
        )
        if result.returncode:
            raise TtsError("FFmpeg could not normalize a voice audition.")
        metadata = validate_wav(temporary, expected_channels=1)
        if metadata["sample_rate"] != 48_000:
            raise TtsError("Normalized voice audition is not 48 kHz.")
        os.replace(temporary, source)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TtsError("Voice audition normalization failed or timed out.") from exc
    finally:
        if temporary.exists():
            temporary.unlink()
    return source


def write_chatterbox_audition_manifest(
    output_paths, manifest_path, *, backend, profiles, text=AUDITION_TEXT
):
    generation_text = pronunciation_text(text)
    text_hash = hashlib.sha256(generation_text.encode("utf-8")).hexdigest()
    candidates = []
    for (label, config), path in zip(profiles, output_paths):
        metadata = validate_wav(path, expected_channels=1)
        candidates.append(
            {
                "audio_sha256": _sha256(path),
                "backend": config.backend,
                "device": config.device,
                "duration_ms": metadata["duration_ms"],
                "file": path.name,
                "generation_parameters": config.generation_parameters,
                "input_text_sha256": text_hash,
                "model": config.model_repository,
                "normalization": {
                    "integrated_lufs_target": -16,
                    "peak_target_dbfs": -3,
                },
                "playback_tempo": config.playback_tempo,
                "revision": config.model_revision,
                "sample_rate": metadata["sample_rate"],
                "seed": config.seed,
                "voice": "model-provided default",
                "voice_profile": config.voice_profile,
            }
        )
    payload = {
        "candidates": candidates,
        "input_text_sha256": text_hash,
        "model_variant": backend.config.model_variant,
        "runtime_version": backend.manifest_metadata["tts_runtime_version"],
        "schema_version": "fc006b.voice-auditions.v1",
    }
    manifest_path.write_text(
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )
    return manifest_path


def normalize_existing_chatterbox_auditions(
    output_directory,
    *,
    backend,
    profiles=CHATTERBOX_AUDITION_PROFILES,
    text=AUDITION_TEXT,
):
    """Normalize a completed raw batch once, then refresh its audited hashes."""

    output_root = Path(output_directory).resolve()
    output_paths = tuple(
        output_root / f"fc006b-chatterbox-{label}.wav" for label, _config in profiles
    )
    if not all(path.is_file() for path in output_paths):
        raise TtsError("All Chatterbox audition WAV files are required.")
    existing_tempos = {}
    manifest_path = output_root / "manifest.json"
    if manifest_path.is_file():
        try:
            existing = json.loads(manifest_path.read_text(encoding="utf-8"))
            existing_tempos = {
                candidate.get("file"): candidate.get("playback_tempo")
                for candidate in existing.get("candidates", [])
                if isinstance(candidate, dict)
            }
        except (OSError, json.JSONDecodeError):
            existing_tempos = {}
    for (_label, config), path in zip(profiles, output_paths):
        metadata = validate_wav(path, expected_channels=1)
        if (
            metadata["sample_rate"] != 48_000
            or existing_tempos.get(path.name) != config.playback_tempo
        ):
            normalize_audition_wav(path, playback_tempo=config.playback_tempo)
    manifest = write_chatterbox_audition_manifest(
        output_paths,
        manifest_path,
        backend=backend,
        profiles=profiles,
        text=text,
    )
    return output_paths, manifest


def create_chatterbox_auditions(
    output_directory,
    *,
    backend,
    profiles=CHATTERBOX_AUDITION_PROFILES,
    text=AUDITION_TEXT,
    replace_existing=False,
):
    if not isinstance(backend, ChatterboxTtsBackend):
        raise TtsError("ChatterboxTtsBackend is required for neural auditions.")
    output_root = Path(output_directory).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    if not profiles or any(
        not isinstance(label, str) or not isinstance(config, NeuralVoiceConfig)
        for label, config in profiles
    ):
        raise TtsError("Audition profiles must be explicit neural configurations.")
    output_paths = tuple(
        output_root / f"fc006b-chatterbox-{label}.wav" for label, _config in profiles
    )
    manifest_path = output_root / "manifest.json"
    existing = tuple(path for path in (*output_paths, manifest_path) if path.exists())
    if existing and not replace_existing:
        raise TtsError("Refusing to overwrite existing voice-audition artifacts.")
    for path in existing:
        path.unlink()

    generation_text = pronunciation_text(text)
    backend.synthesize_profiles(
        generation_text,
        tuple(config for _label, config in profiles),
        output_paths,
    )
    for (_label, config), path in zip(profiles, output_paths):
        normalize_audition_wav(path, playback_tempo=config.playback_tempo)
    write_chatterbox_audition_manifest(
        output_paths,
        manifest_path,
        backend=backend,
        profiles=profiles,
        text=text,
    )
    return output_paths, manifest_path
