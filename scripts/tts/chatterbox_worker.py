#!/usr/bin/env python3
"""Offline JSON worker for the isolated official Chatterbox runtime."""

import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import random
import re
import sys
import wave


MODEL_REPOSITORY = "ResembleAI/chatterbox"
MODEL_VARIANT = "english-default"
REVISION = re.compile(r"[0-9a-f]{40}")
PARALINGUISTIC = re.compile(r"\[(?:chuckle|laugh|gasp|sigh|cough)\]", re.IGNORECASE)
TASK_KEYS = frozenset(
    ("generation_parameters", "output", "seed", "text", "voice_profile")
)
PARAMETER_KEYS = frozenset(
    ("cfg_weight", "exaggeration", "min_p", "repetition_penalty", "temperature", "top_p")
)


class WorkerError(Exception):
    pass


def _local_json(path, *, must_exist):
    if "://" in str(path).lower():
        raise WorkerError("Worker JSON paths must be local.")
    resolved = Path(path).resolve()
    if resolved.suffix.lower() != ".json":
        raise WorkerError("Worker control files must be JSON.")
    if must_exist and not resolved.is_file():
        raise WorkerError("Worker request file is missing.")
    return resolved


def _number(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WorkerError(f"{name} must be numeric.")
    converted = float(value)
    if not math.isfinite(converted) or not low <= converted <= high:
        raise WorkerError(f"{name} is outside the supported range.")
    return converted


def _validate_task(task, workspace):
    if not isinstance(task, dict) or set(task) != TASK_KEYS:
        raise WorkerError("Worker task schema is invalid.")
    text = task["text"]
    if not isinstance(text, str) or not text.strip() or len(text) > 1000:
        raise WorkerError("Worker text must be non-empty and bounded.")
    if PARALINGUISTIC.search(text):
        raise WorkerError("Paralinguistic tags are disabled for Magicscore narration.")
    output_name = task["output"]
    if (
        not isinstance(output_name, str)
        or not output_name
        or Path(output_name).name != output_name
        or Path(output_name).suffix.lower() != ".wav"
        or "://" in output_name.lower()
    ):
        raise WorkerError("Worker output must be one relative WAV filename.")
    output = (workspace / output_name).resolve()
    if not output.is_relative_to(workspace) or output.exists():
        raise WorkerError("Worker output is unsafe or already exists.")
    seed = task["seed"]
    if isinstance(seed, bool) or not isinstance(seed, int) or not 0 <= seed <= 2**32 - 1:
        raise WorkerError("Worker seed must be an unsigned 32-bit integer.")
    profile = task["voice_profile"]
    if profile not in {"neutral-analyst", "energetic-analyst", "restrained-analyst"}:
        raise WorkerError("Worker voice profile is unsupported.")
    params = task["generation_parameters"]
    if not isinstance(params, dict) or set(params) != PARAMETER_KEYS:
        raise WorkerError("Worker generation parameter schema is invalid.")
    validated = {
        "cfg_weight": _number(params["cfg_weight"], "cfg_weight", 0.30, 0.60),
        "exaggeration": _number(params["exaggeration"], "exaggeration", 0.30, 0.65),
        "min_p": _number(params["min_p"], "min_p", 0.01, 0.20),
        "repetition_penalty": _number(
            params["repetition_penalty"], "repetition_penalty", 1.00, 1.50
        ),
        "temperature": _number(params["temperature"], "temperature", 0.50, 1.00),
        "top_p": _number(params["top_p"], "top_p", 0.80, 1.00),
    }
    return text.strip(), output, seed, profile, validated


def _validate_request(payload, workspace, runtime_root):
    required = {
        "device", "language", "model_repository", "model_revision", "model_variant",
        "offline", "runtime_package_version", "schema_version", "tasks",
    }
    if not isinstance(payload, dict) or set(payload) != required:
        raise WorkerError("Worker request schema is invalid.")
    if payload["schema_version"] != 1 or payload["offline"] is not True:
        raise WorkerError("Worker requires schema version 1 and offline mode.")
    if payload["model_repository"] != MODEL_REPOSITORY:
        raise WorkerError("Worker accepts only the official Chatterbox repository.")
    if payload["model_variant"] != MODEL_VARIANT or payload["language"] != "en":
        raise WorkerError("Worker supports only the default English model.")
    revision = payload["model_revision"]
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise WorkerError("Worker model revision must be a commit hash.")
    device = payload["device"]
    if device not in {"cpu", "cuda"}:
        raise WorkerError("Worker device must be cpu or cuda.")
    version = payload["runtime_package_version"]
    if not isinstance(version, str) or not version.strip():
        raise WorkerError("Worker runtime version must be pinned.")
    model_root = (runtime_root / "models").resolve()
    model_path = (model_root / revision).resolve()
    if not model_path.is_relative_to(model_root):
        raise WorkerError("Worker model path escapes the runtime.")
    required_files = (
        "conds.pt", "s3gen.safetensors", "t3_cfg.safetensors",
        "tokenizer.json", "ve.safetensors",
    )
    if not model_path.is_dir() or any(
        not (model_path / filename).is_file() for filename in required_files
    ):
        raise WorkerError("Pinned local Chatterbox model is incomplete.")
    tasks = payload["tasks"]
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 64:
        raise WorkerError("Worker task list must contain 1..64 entries.")
    validated_tasks = tuple(_validate_task(task, workspace) for task in tasks)
    if len({task[1].name for task in validated_tasks}) != len(validated_tasks):
        raise WorkerError("Worker output names must be unique.")
    return device, version, revision, model_path, validated_tasks


def _wav_metadata(path):
    try:
        with wave.open(str(path), "rb") as source:
            if (
                source.getcomptype() != "NONE"
                or source.getnchannels() != 1
                or source.getframerate() <= 0
                or source.getnframes() <= 0
            ):
                raise WorkerError("Generated WAV is not valid mono PCM audio.")
            return {
                "channels": source.getnchannels(),
                "duration_ms": round(source.getnframes() * 1000 / source.getframerate()),
                "sample_rate": source.getframerate(),
            }
    except (OSError, EOFError, wave.Error) as exc:
        raise WorkerError("Generated WAV is unreadable.") from exc


def _write_response(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, sort_keys=True, ensure_ascii=True) + "\n",
        encoding="utf-8",
    )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    parser.add_argument("--response", required=True)
    parser.add_argument("--runtime-root", required=True)
    args = parser.parse_args(argv)
    response = None
    try:
        request = _local_json(args.request, must_exist=True)
        response = _local_json(args.response, must_exist=False)
        if response.exists() or response.parent != request.parent:
            raise WorkerError("Worker response must be a new sibling of its request.")
        runtime_root = Path(args.runtime_root).resolve()
        if not runtime_root.is_dir():
            raise WorkerError("Worker runtime root is missing.")
        payload = json.loads(request.read_text(encoding="utf-8"))
        device, expected_version, revision, model_path, tasks = _validate_request(
            payload, request.parent.resolve(), runtime_root
        )

        os.environ["HF_HOME"] = str(runtime_root / "cache/huggingface")
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        import numpy
        import torch
        import torchaudio
        from chatterbox.tts import ChatterboxTTS

        runtime_version = importlib.metadata.version("chatterbox-tts")
        if runtime_version != expected_version:
            raise WorkerError("Installed Chatterbox version does not match the request.")
        if device == "cuda" and not torch.cuda.is_available():
            raise WorkerError("CUDA was requested but is unavailable in the neural runtime.")
        cuda_available = torch.cuda.is_available()
        cuda_device_name = None
        if device == "cuda":
            cuda_device_name = torch.cuda.get_device_name(torch.cuda.current_device())
            torch.cuda.reset_peak_memory_stats()
        torch.set_num_threads(max(1, min(8, os.cpu_count() or 1)))
        torch.use_deterministic_algorithms(True, warn_only=True)
        if hasattr(torch.backends, "cudnn"):
            torch.backends.cudnn.benchmark = False
            torch.backends.cudnn.deterministic = True

        model = ChatterboxTTS.from_local(model_path, device)
        model_devices = {
            parameter.device.type
            for component in (model.t3, model.s3gen, model.ve)
            for parameter in component.parameters()
        }
        if model_devices != {device}:
            raise WorkerError("Chatterbox model tensors are not on the requested device.")
        model_device = next(iter(model_devices))
        model_allocated_bytes = (
            torch.cuda.memory_allocated() if device == "cuda" else None
        )
        model_reserved_bytes = (
            torch.cuda.memory_reserved() if device == "cuda" else None
        )
        outputs = []
        for text, output, seed, profile, generation_parameters in tasks:
            random.seed(seed)
            numpy.random.seed(seed)
            torch.manual_seed(seed)
            if device == "cuda":
                torch.cuda.manual_seed_all(seed)
            waveform = model.generate(text, **generation_parameters)
            if waveform.ndim != 2 or waveform.shape[0] != 1 or not torch.isfinite(waveform).all():
                raise WorkerError("Chatterbox returned invalid or non-finite samples.")
            torchaudio.save(
                str(output), waveform.cpu(), model.sr,
                encoding="PCM_S", bits_per_sample=16,
            )
            metadata = _wav_metadata(output)
            if metadata["duration_ms"] > 120_000:
                raise WorkerError("Chatterbox produced implausibly long audio.")
            metadata.update(
                {
                    "output": output.name,
                    "peak_sample": float(waveform.abs().max().item()),
                    "seed": seed,
                    "voice_profile": profile,
                }
            )
            outputs.append(metadata)

        _write_response(
            response,
            {
                "cuda_available": cuda_available,
                "cuda_device_name": cuda_device_name,
                "cuda_peak_allocated_bytes": (
                    torch.cuda.max_memory_allocated() if device == "cuda" else None
                ),
                "cuda_peak_reserved_bytes": (
                    torch.cuda.max_memory_reserved() if device == "cuda" else None
                ),
                "device": device,
                "model_allocated_bytes": model_allocated_bytes,
                "model_device": model_device,
                "model_repository": MODEL_REPOSITORY,
                "model_revision": revision,
                "model_reserved_bytes": model_reserved_bytes,
                "model_variant": MODEL_VARIANT,
                "outputs": outputs,
                "runtime_version": runtime_version,
                "success": True,
                "torch_version": torch.__version__,
            },
        )
        return 0
    except Exception as exc:
        if response is not None:
            try:
                _write_response(
                    response,
                    {
                        "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                        "success": False,
                    },
                )
            except OSError:
                pass
        print(f"Chatterbox worker failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
