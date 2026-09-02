# Local Chatterbox Runtime

FC-006B keeps neural speech outside the Django virtual environment. The ignored
runtime root is `.runtime/tts/chatterbox/`; model weights and package files are
operational assets, not source artifacts.

## Pinned components

- Official package: `chatterbox-tts==0.1.7` from PyPI.
- Compatibility pin: `setuptools==80.9.0` (Perth 1.0.1 still imports
  `pkg_resources`, which is unavailable with Setuptools 84).
- Official model: `ResembleAI/chatterbox`.
- Model revision: `5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18`.
- Model variant: original English model with its built-in/default conditionals.
- No reference audio or voice cloning is used.

The Chatterbox code repository and the selected Hugging Face model card identify
their licenses as MIT. MIT permits commercial use subject to its conditions,
including preservation of the copyright and permission notice in substantial
copies. This is a record of upstream terms, not legal advice. The official runtime
also applies Resemble AI's Perth neural watermark to generated audio.

## Recreate the isolated runtime

Run these commands from the repository root. Network access is needed only for the
two installation commands and the pinned official model download.

```bash
python3 -m venv .runtime/tts/chatterbox/venv
.runtime/tts/chatterbox/venv/bin/pip install chatterbox-tts==0.1.7
.runtime/tts/chatterbox/venv/bin/pip install setuptools==80.9.0
HF_HOME="$PWD/.runtime/tts/chatterbox/cache/huggingface" \
  .runtime/tts/chatterbox/venv/bin/python -c \
  "from huggingface_hub import snapshot_download; snapshot_download(repo_id='ResembleAI/chatterbox', revision='5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18', local_dir='.runtime/tts/chatterbox/models/5bb1f6ee58e50c3b8d408bc82a6d3740c2db6e18', allow_patterns=['ve.safetensors','t3_cfg.safetensors','s3gen.safetensors','tokenizer.json','conds.pt'])"
```

No global install, `sudo`, system-Python modification, or change to the project's
`.venv` is required. The main application uses only standard-library JSON and
`subprocess` for this boundary.

## Offline operation

`ChatterboxTtsBackend` invokes the worker with an argument list, `shell=False`, an
explicit timeout, and a deterministic local JSON request. It sets
`HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1`. The worker loads the commit-named
directory with `ChatterboxTTS.from_local`; normal synthesis has no model-repository
lookup and requires no network.

The worker accepts relative WAV output names only, validates the configured model
inside the runtime boundary, rejects URLs and paralinguistic tags, and never accepts
an audio prompt. A batch loads the model once and generates its cues sequentially.

## Device policy

The typed configuration allows `cpu` or `cuda`. CUDA is used only when explicitly
configured and available. The FC-006B reference runtime was validated on CPU because
the local NVIDIA driver was unavailable. A missing requested CUDA device is a
controlled worker error; drivers are never changed by this setup.

## Human audition

The opt-in integration test creates the ignored files under
`artifacts/content/demo/voice-auditions/` and one full
`artifacts/content/demo/fc006b-neural-voice-demo.mp4`. Profile A is the technical
production candidate, not a permanent subjective voice choice. Human listening is
required before changing any global production selection. The retained Chatterbox
profiles use a pitch-preserving `0.88` playback tempo following initial human pace
review; model generation controls and default voice conditionals are unchanged.

```bash
RUN_NEURAL_TTS_INTEGRATION=1 .venv/bin/python manage.py test \
  tests.integration.test_neural_tts_integration \
  --settings=config.settings_test --verbosity=2
```

For a video-only retry after all three validated audition files and their manifest
already exist, add `REUSE_NEURAL_AUDITIONS=1`. This avoids an unnecessary second
three-profile CPU batch; it never changes the profile or model selection.
