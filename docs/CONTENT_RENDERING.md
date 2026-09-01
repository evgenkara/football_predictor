# Magicscore Vertical Content Rendering

## Boundary and identity

FC-004 is a downstream presentation layer. Its only domain input is one persisted
`ContentItem`; it reads `ContentItem.structured_payload`, `title`, `hook`, and
`script_text` and does not reconstruct content from `Match`, `PredictionSnapshot`,
provider data, or prediction services. The supported input contract is a `READY`
item whose item and payload versions are both `content.v1`.

The renderer identity is explicit and persisted on every attempt:

```text
renderer_name    magicscore_vertical
renderer_version fc004.v1
```

The caller supplies a unique render key. A successful attempt under that key is
idempotently returned. A failed or in-progress key is not reused; a retry receives a
new key so all attempts remain auditable.

## Input and deterministic timeline

The renderer validates only the shape it must display: match names, tournament,
kickoff text, narrative sections, CTA, generator metadata, and any provided signal
labels and decimal probabilities. Probabilities must be finite values in `0..1`.
It does not repeat FC-003's selection, ranking, provenance, or prediction rules.

The renderer first builds an immutable scene timeline. Timing is fixed and has no
randomness:

| Scene | Duration |
| --- | ---: |
| brand intro | 3 seconds |
| match title | 4 seconds |
| primary signal, when present | 4 seconds |
| each provided supporting signal, maximum two | 3 seconds |
| match context, when prediction is absent | 5 seconds |
| CTA | 4 seconds |

Prediction videos therefore last 15–21 seconds according to provided supporting
signals. A prediction-free Match Preview lasts 16 seconds. Signal order is the
payload order selected by FC-003; the renderer never ranks it again.

## Video and visual system

Output is a silent 1080×1920 (9:16), 30 fps, H.264 MP4 with `yuv420p` pixel format.
FC-004 contains no audio, TTS, music, captions, or synchronized subtitles.

`content_engine.rendering.design` owns the semantic dark-first color roles:
background, surface, elevated surface, primary and secondary text, primary and
secondary accents, success, warning, and error. Rendering code consumes these
tokens rather than defining scene-local colors. Branding is the text wordmark
`MAGICSCORE`; there are no team/provider logos, external images, or match footage.

Critical content stays inside defined top, bottom, and side safe zones. Prediction
scenes show the payload label, whole display percentage, and a bar whose width is
the unmodified decimal probability.

## Typography and frame generation

Pillow generates one deterministic static PNG per scene. Text is measured, wrapped,
and reduced only within bounded font sizes so long names cannot escape their layout
box. Runtime font discovery prefers the locally installed DejaVu Sans Bold, then
Ubuntu Sans Bold, then DejaVu Sans. Font files are never copied into the repository.
Absence of every supported local font is a controlled render failure.

Intermediate PNG files live in an operating-system temporary directory and are
removed on success or failure. Final artifacts use the logical
path `artifacts/content/renders/YYYY/MM/` and a collision-safe filename derived from
the content key and render key. The database stores only that relative logical path.

## FFmpeg safety and artifact validation

All media subprocess execution is isolated in `content_engine.rendering.ffmpeg`.
It passes an argument list to `subprocess.run` with `shell=False`, captures output,
uses bounded timeouts, disables interactive input, and allows only locally generated
PNG inputs in one controlled workspace. URLs, arbitrary command fragments, unsafe
filenames, and overwriting existing outputs are rejected. FFmpeg produces no audio.

After encoding, ffprobe must find a readable video stream with 1080×1920 dimensions,
H.264 codec, 30 fps, and positive duration. The probed duration is persisted. A
streaming SHA-256 pass calculates and persists the lowercase hexadecimal artifact
digest without loading the whole MP4 into memory.

## Artifact lifecycle, failure, and retry

Each new attempt is persisted as `QUEUED`, then moves to `RENDERING`, and finally to
`SUCCEEDED` only after probe and hash validation. Successful metadata includes the
dimensions, FPS, actual duration, relative artifact path, hash, and finish time. A
validated success moves the item from `READY` through rendering to `RENDERED`.

Payload, font, frame, FFmpeg, ffprobe, file, and hashing failures move that attempt
to `FAILED`, retain a concise error, clear artifact metadata, remove any partial
output, and return an in-progress item to `READY`. A render failure does not mark the
content item failed. FC-004 creates no `PublicationJob` and publishes nothing.

FC-005 can evolve motion and reusable visual composition without changing the
content-only input boundary or immutable timeline stage. FC-006 can add a separate
voice and caption layer while preserving this silent-video foundation. Neither
future layer may reach backward into providers or prediction inference.
