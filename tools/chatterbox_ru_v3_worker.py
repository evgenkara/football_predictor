"""Offline, GPU-only Russian Chatterbox V3 renderer. Load model once per video.

Invoke from a dedicated local Python environment with torch and chatterbox-tts.
No eSpeak fallback, no uploaded reference voices, no cloud TTS.
"""

import json
import os
from pathlib import Path
import sys
import wave


def run(request_file, output_dir):
    if os.environ.get("HF_HUB_OFFLINE") != "1" or os.environ.get("TRANSFORMERS_OFFLINE") != "1":
        raise RuntimeError("Chatterbox V3 must run with offline Hugging Face caches.")
    document = json.loads(Path(request_file).read_text(encoding="utf-8"))
    texts = document.get("texts")
    if document.get("language") != "ru" or not isinstance(texts, list) or len(texts) != 5:
        raise ValueError("Expected five Russian speech cues.")
    if not all(isinstance(text, str) and 1 <= len(text.strip()) <= 220 for text in texts):
        raise ValueError("Invalid Russian narration text.")
    import torch
    from chatterbox.mtl_tts import ChatterboxMultilingualTTS

    if not torch.cuda.is_available():
        raise RuntimeError("A working NVIDIA CUDA device is required for neural Russian speech.")
    torch.manual_seed(20261118)
    model = ChatterboxMultilingualTTS.from_pretrained(device="cuda", t3_model="v3")
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        raise RuntimeError("Voice workspace must be empty.")
    for index, text in enumerate(texts):
        waveform = model.generate(text, language_id="ru")
        signal = waveform.detach().float().cpu().flatten()
        if not signal.numel() or not torch.isfinite(signal).all():
            raise RuntimeError("Multilingual TTS produced non-finite or empty audio.")
        signal = torch.clamp(signal, -0.999, 0.999)
        samples = (signal.numpy() * 32767).astype("<i2")
        dest = root / f"cue-{index:02d}.wav"
        with wave.open(str(dest), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(model.sr)
            f.writeframes(samples.tobytes())
        seconds = len(samples) / model.sr
        if not 0.25 <= seconds <= 45:
            raise RuntimeError("Neural cue duration is implausible.")
    print(json.dumps({
        "tts": "ChatterboxMultilingualTTS", "model": "v3",
        "language": "ru", "device": "cuda",
        "count": len(texts), "watermarked_by_model": True,
    }))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("usage: chatterbox_ru_v3_worker.py request.json output_dir")
    run(sys.argv[1], sys.argv[2])
