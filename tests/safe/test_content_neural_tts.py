import ast
from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase

from content_engine.audio.auditions import (
    create_chatterbox_auditions,
    normalize_audition_wav,
)
from content_engine.audio.captions import render_ass
from content_engine.audio.models import NarrationCue, NarrationPlan, NeuralVoiceConfig
from content_engine.audio.profiles import (
    CHATTERBOX_AUDITION_PROFILES,
    PRODUCTION_CANDIDATE_VOICE_CONFIG,
)
from content_engine.audio.tts import (
    ChatterboxTtsBackend,
    EspeakNgBackend,
    TtsBackend,
    TtsError,
    synthesize_plan,
    validate_wav,
)
from content_engine.audio.narration import NarrationDoesNotFit
from tests.safe.test_content_audio import make_wav


def fake_runtime(root, config=None):
    config = config or NeuralVoiceConfig()
    runtime = Path(root) / "runtime"
    python = runtime / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("python")
    model = runtime / "models" / config.model_revision
    model.mkdir(parents=True)
    for filename in (
        "conds.pt", "s3gen.safetensors", "t3_cfg.safetensors",
        "tokenizer.json", "ve.safetensors",
    ):
        (model / filename).write_bytes(b"model")
    worker = Path(root) / "worker.py"
    worker.write_text("# worker")
    return runtime, worker


def worker_success(args, **_kwargs):
    request = Path(args[args.index("--request") + 1])
    response = Path(args[args.index("--response") + 1])
    payload = json.loads(request.read_text())
    outputs = []
    for task in payload["tasks"]:
        output = request.parent / task["output"]
        make_wav(output, 500, rate=24_000)
        outputs.append(
            {
                "channels": 1,
                "duration_ms": 500,
                "output": output.name,
                "sample_rate": 24_000,
            }
        )
    response.write_text(
        json.dumps(
            {
                "cuda_available": payload["device"] == "cuda",
                "cuda_device_name": (
                    "NVIDIA GeForce RTX 3060" if payload["device"] == "cuda" else None
                ),
                "cuda_peak_allocated_bytes": 2_000_000 if payload["device"] == "cuda" else None,
                "cuda_peak_reserved_bytes": 3_000_000 if payload["device"] == "cuda" else None,
                "device": payload["device"],
                "model_allocated_bytes": 1_000_000 if payload["device"] == "cuda" else None,
                "model_device": payload["device"],
                "model_repository": payload["model_repository"],
                "model_revision": payload["model_revision"],
                "model_reserved_bytes": 1_500_000 if payload["device"] == "cuda" else None,
                "model_variant": payload["model_variant"],
                "outputs": outputs,
                "runtime_version": payload["runtime_package_version"],
                "success": True,
                "torch_version": "2.6.0+cu124",
            }
        )
    )
    return SimpleNamespace(returncode=0, stdout="", stderr="")


class NeuralVoiceConfigTests(SimpleTestCase):
    def test_production_candidate_config_is_immutable(self):
        config = PRODUCTION_CANDIDATE_VOICE_CONFIG
        with self.assertRaises(FrozenInstanceError):
            config.device = "cuda"

    def test_unsupported_device_and_extreme_controls_are_rejected(self):
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(device="rocm")
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(exaggeration=1.0)
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(cfg_weight=0.0)
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(temperature=2.0)
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(playback_tempo=0.80)

    def test_backend_identity_is_deterministic_and_revision_sensitive(self):
        first = NeuralVoiceConfig()
        second = NeuralVoiceConfig()
        changed = NeuralVoiceConfig(seed=first.seed + 1)
        self.assertEqual(first.identity, second.identity)
        self.assertNotEqual(first.identity, changed.identity)

    def test_revision_cannot_path_traverse(self):
        with self.assertRaises(ValueError):
            NeuralVoiceConfig(model_revision="../models/unsafe")


class ChatterboxAdapterTests(SimpleTestCase):
    def backend(self, root, config=None, **kwargs):
        config = config or NeuralVoiceConfig()
        runtime, worker = fake_runtime(root, config)
        return ChatterboxTtsBackend(
            config, runtime_root=runtime, worker_script=worker, **kwargs
        )

    def test_backend_conforms_to_tts_boundary(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertIsInstance(self.backend(root), TtsBackend)

    def test_local_json_worker_uses_shell_false_and_explicit_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root, timeout=321)
            output = Path(root) / "workspace/cue.wav"
            with patch("subprocess.run", side_effect=worker_success) as run:
                backend.synthesize(
                    "North City against South United.", output_path=output,
                    voice=backend.config.voice, speaking_rate=None,
                )
            self.assertTrue(output.is_file())
            self.assertIs(run.call_args.kwargs["shell"], False)
            self.assertEqual(run.call_args.kwargs["timeout"], 321)
            command = run.call_args.args[0]
            self.assertEqual(Path(command[0]), backend.python)
            self.assertEqual(Path(command[1]), backend.worker_script)
            self.assertNotIn("-c", command)

    def test_request_has_no_reference_audio_or_network_location(self):
        captured = {}

        def complete(args, **kwargs):
            request = Path(args[args.index("--request") + 1])
            captured.update(json.loads(request.read_text()))
            return worker_success(args, **kwargs)

        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root)
            with patch("subprocess.run", side_effect=complete):
                backend.synthesize(
                    "A factual cue.", output_path=Path(root) / "work/cue.wav",
                    voice=backend.config.voice, speaking_rate=None,
                )
        serialized = json.dumps(captured).lower()
        self.assertNotIn("audio_prompt", serialized)
        self.assertNotIn("://", serialized)
        self.assertTrue(captured["offline"])

    def test_explicit_cuda_is_forwarded_and_verified_without_cpu_fallback(self):
        config = replace(PRODUCTION_CANDIDATE_VOICE_CONFIG, device="cuda")
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root, config=config)
            with patch("subprocess.run", side_effect=worker_success):
                backend.synthesize(
                    "A CUDA smoke cue.", output_path=Path(root) / "work/cue.wav",
                    voice=config.voice, speaking_rate=None,
                )
        self.assertEqual(backend.last_worker_metadata["device"], "cuda")
        self.assertEqual(backend.last_worker_metadata["model_device"], "cuda")
        self.assertEqual(
            backend.last_worker_metadata["cuda_device_name"],
            "NVIDIA GeForce RTX 3060",
        )

    def test_explicit_cuda_rejects_worker_cpu_fallback(self):
        def false_fallback(args, **kwargs):
            result = worker_success(args, **kwargs)
            response = Path(args[args.index("--response") + 1])
            payload = json.loads(response.read_text())
            payload.update({"cuda_available": False, "device": "cpu", "model_device": "cpu"})
            response.write_text(json.dumps(payload))
            return result

        config = replace(PRODUCTION_CANDIDATE_VOICE_CONFIG, device="cuda")
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root, config=config)
            with patch("subprocess.run", side_effect=false_fallback), self.assertRaisesRegex(
                TtsError, "different device"
            ):
                backend.synthesize(
                    "A CUDA-only cue.", output_path=Path(root) / "work/cue.wav",
                    voice=config.voice, speaking_rate=None,
                )

    def test_url_output_and_wpm_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root)
            with self.assertRaises(TtsError):
                backend.synthesize(
                    "text", output_path="https://example.invalid/audio.wav",
                    voice=backend.config.voice, speaking_rate=None,
                )
            with self.assertRaises(TtsError):
                backend.synthesize(
                    "text", output_path=Path(root) / "audio.wav",
                    voice=backend.config.voice, speaking_rate=165,
                )

    def test_worker_failure_is_controlled(self):
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root)
            with patch(
                "subprocess.run",
                return_value=SimpleNamespace(returncode=2, stdout="", stderr="failed"),
            ), self.assertRaisesRegex(TtsError, "worker failed"):
                backend.synthesize(
                    "text", output_path=Path(root) / "work/cue.wav",
                    voice=backend.config.voice, speaking_rate=None,
                )

    def test_missing_runtime_and_model_are_controlled(self):
        with tempfile.TemporaryDirectory() as root:
            worker = Path(root) / "worker.py"
            worker.write_text("# worker")
            with self.assertRaisesRegex(TtsError, "runtime"):
                ChatterboxTtsBackend(
                    NeuralVoiceConfig(), runtime_root=Path(root) / "missing",
                    worker_script=worker,
                )
            runtime, worker = fake_runtime(root)
            shutil.rmtree(runtime / "models")
            with self.assertRaisesRegex(TtsError, "model"):
                ChatterboxTtsBackend(
                    NeuralVoiceConfig(), runtime_root=runtime, worker_script=worker
                )

    def test_manifest_metadata_contains_precise_provenance(self):
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root)
            with patch("subprocess.run", side_effect=worker_success):
                backend.synthesize(
                    "text", output_path=Path(root) / "work/cue.wav",
                    voice=backend.config.voice, speaking_rate=None,
                )
            metadata = backend.manifest_metadata
        self.assertEqual(metadata["tts_model_repository"], "ResembleAI/chatterbox")
        self.assertEqual(metadata["tts_model_revision"], backend.config.model_revision)
        self.assertIn("chatterbox-tts==0.1.7", metadata["tts_runtime_version"])
        self.assertEqual(metadata["seed"], 20260902)

    def test_audition_batch_writes_three_profiles_and_relative_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            backend = self.backend(root)
            output = Path(root) / "auditions"
            with patch("subprocess.run", side_effect=worker_success) as run, patch(
                "content_engine.audio.auditions.normalize_audition_wav",
                side_effect=lambda path, **_kwargs: path,
            ):
                paths, manifest_path = create_chatterbox_auditions(
                    output,
                    backend=backend,
                    profiles=CHATTERBOX_AUDITION_PROFILES,
                )
            manifest = json.loads(manifest_path.read_text())
        self.assertEqual(len(paths), 3)
        self.assertEqual(len(run.call_args_list), 1)
        self.assertEqual(len(manifest["candidates"]), 3)
        self.assertEqual(
            [candidate["file"] for candidate in manifest["candidates"]],
            [
                "fc006b-chatterbox-a.wav",
                "fc006b-chatterbox-b.wav",
                "fc006b-chatterbox-c.wav",
            ],
        )
        self.assertNotIn(str(Path(root).resolve()), json.dumps(manifest))

    def test_audition_normalization_is_local_bounded_and_48khz(self):
        with tempfile.TemporaryDirectory() as root:
            source = make_wav(Path(root) / "audition.wav", 500, rate=24_000)

            def normalize(args, **_kwargs):
                make_wav(args[-1], 500, rate=48_000)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            with patch("subprocess.run", side_effect=normalize) as run:
                normalize_audition_wav(source)
            command = run.call_args.args[0]
            filters = command[command.index("-filter:a") + 1]
            self.assertIn("atempo=0.880000", filters)
            self.assertIn("loudnorm=I=-16:TP=-3:LRA=7", filters)
            self.assertIn("48000", command)
            self.assertIs(run.call_args.kwargs["shell"], False)
            self.assertEqual(validate_wav(source)["sample_rate"], 48_000)


class NeuralFitTests(SimpleTestCase):
    class BatchBackend:
        name = "chatterbox"
        version = "test"
        supports_rate_adjustment = False

        def __init__(self, duration_ms):
            self.duration_ms = duration_ms
            self.calls = []

        def synthesize_batch(self, items, *, voice, speaking_rate):
            self.calls.append((tuple(items), voice, speaking_rate))
            for _text, output in items:
                make_wav(output, self.duration_ms)

    def plan(self, maximum=1000):
        return NarrationPlan(
            "en", 1500,
            (NarrationCue("cue", "scene", "Text.", 0, maximum, maximum, "Text."),),
        )

    def test_approved_slower_playback_is_remeasured_and_accepted(self):
        backend = self.BatchBackend(800)

        def slow(path, factor, **_kwargs):
            self.assertEqual(factor, 0.88)
            make_wav(path, 909)

        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.audio.tts._tempo_adjust", side_effect=slow
        ):
            measured, _files, rates, tempo = synthesize_plan(
                self.plan(), backend=backend, voice_config=NeuralVoiceConfig(),
                workspace=root,
            )
        self.assertEqual(measured.cues[0].audio_duration_ms, 909)
        self.assertEqual(rates, (None,))
        self.assertEqual(tempo, (0.88,))
        self.assertEqual(len(backend.calls), 1)
        self.assertIn("0:00:00.00,0:00:00.90", render_ass(measured))
        self.assertIn("Text.", render_ass(measured))

    def test_playback_is_not_sped_back_up_to_squeeze_a_cue(self):
        backend = self.BatchBackend(900)

        def slow(path, factor, **_kwargs):
            self.assertEqual(factor, 0.88)
            make_wav(path, 1023)

        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.audio.tts._tempo_adjust", side_effect=slow
        ) as adjusted, self.assertRaises(NarrationDoesNotFit):
            synthesize_plan(
                self.plan(), backend=backend, voice_config=NeuralVoiceConfig(),
                workspace=root,
            )
        adjusted.assert_called_once()

    def test_excessive_duration_fails_without_truncation(self):
        backend = self.BatchBackend(2000)

        def slow(path, _factor, **_kwargs):
            make_wav(path, 2273)

        with tempfile.TemporaryDirectory() as root, patch(
            "content_engine.audio.tts._tempo_adjust", side_effect=slow
        ) as adjusted, self.assertRaises(NarrationDoesNotFit):
            synthesize_plan(
                self.plan(), backend=backend, voice_config=NeuralVoiceConfig(),
                workspace=root,
            )
        adjusted.assert_called_once()


class BackendRegressionAndSecurityTests(SimpleTestCase):
    def test_espeak_backend_remains_usable_when_installed(self):
        if not shutil.which("espeak-ng"):
            self.skipTest("espeak-ng is not installed")
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "diagnostic.wav"
            EspeakNgBackend().synthesize(
                "Diagnostic voice.", output_path=output, voice="en-us", speaking_rate=165
            )
            self.assertGreater(output.stat().st_size, 0)

    def test_worker_and_adapter_have_no_provider_or_social_imports(self):
        repo = Path(__file__).resolve().parents[2]
        paths = (
            repo / "content_engine/audio/tts.py",
            repo / "scripts/tts/chatterbox_worker.py",
        )
        forbidden = ("data_collector", "football", "predictions", "social", "requests", "httpx")
        violations = []
        for path in paths:
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                module = None
                if isinstance(node, ast.ImportFrom):
                    module = node.module
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name.startswith(forbidden):
                            violations.append(f"{path.name}: {alias.name}")
                if module and module.startswith(forbidden):
                    violations.append(f"{path.name}: {module}")
        self.assertEqual(violations, [])

    def test_adapter_never_enables_shell_execution(self):
        source = (
            Path(__file__).resolve().parents[2] / "content_engine/audio/tts.py"
        ).read_text().replace(" ", "")
        self.assertNotIn("shell=True", source)
        self.assertIn("shell=False", source)
