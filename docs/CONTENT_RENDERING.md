# Magicscore Vertical Content Rendering

## Boundary and identity

FC-005B refines FC-005 at the presentation layer and adds resolved local crest
inputs. Its factual input remains one persisted READY `ContentItem` whose item and
structured payload versions are both `content.v1`. It never changes match or signal
selection, probabilities, supporting signals, narrative text, or CTA.

```text
content.v1
    ↓ validation + human kickoff presentation
canonical team IDs → approved TeamCrestAsset resolution
    ↓
immutable Scene / Timeline + RenderAssetBundle
    ↓ pure absolute-time choreography
SceneMotionState per frame
    ↓ local Pillow composition
consecutive PNG frames
    ↓ controlled FFmpeg
silent validated MP4
```

Every new attempt persists `renderer_name=magicscore_vertical` and
`renderer_version=fc005b.v1`. Existing `fc004.v1` and `fc005.v1` attempts remain
historical. The caller-supplied render key remains idempotency identity; retries use
a new key.

Both canonical crests are mandatory. High-level orchestration resolves them through
the approved local asset layer before pure composition. The immutable
`RenderAssetBundle` is the only crest input to frame code. Rendering never downloads
an asset or calls a provider. See [Content Assets](CONTENT_ASSETS.md).

## Immutable timeline and absolute frame time

FC-005B preserves scene types and ordering with a faster semantic timing profile:

| Scene | Duration |
| --- | ---: |
| brand impact | 800 ms |
| match identity | 2,400 ms |
| primary signal | 3,200 ms |
| each supporting signal | 2,400 ms |
| match context (preview only) | 2,600 ms |
| CTA | 1,800 ms |

A prediction-free preview lasts 7,600 ms. Prediction of the Day lasts 8,200 ms with
only the primary signal and 13,000 ms with two supporting signals. Every duration is
integer-frame-aligned at 30 fps; 13,000 ms produces exactly 390 frames.

Motion never advances mutable animation state. Each frame derives an exact rational
timestamp from its integer index, then uses half-open scene ownership
`[start_ms, end_ms)`. A boundary frame belongs to the new scene and the final valid
frame is strictly before the timeline end.

## Motion and hierarchy

`content_engine.rendering.motion` owns semantic fast/normal/slow, reveal, stagger,
and transition durations plus pure bounded easing roles. `SceneMotionState` contains
opacity, translation, scale, staged progress, accent progress, probability progress,
and deterministic whole percentage. It depends only on scene and absolute local
time; there is no clock, randomness, particle state, shake, spin, glitch, or flash.

The first 800 ms combines MAGICSCORE, hook, accent sweep, pitch geometry, and a small
procedural football trajectory. The match scene immediately stages large untinted
home and away crests with restrained 0.88→1.0 scale, opacity, and vertical entrance,
then team names, VS, competition, and kickoff. Slide/fade, emphasis rise, and pitch
line/ball movement increase energy while retaining readable holds.

The probability animation is presentation-only. Current bar value is stored payload
probability multiplied by eased reveal; it cannot exceed the payload value and ends
exactly at it. Whole percentage uses deterministic half-up rounding.

## Visual system and football language

`content_engine.rendering.design` owns an energetic dark-first palette: deep navy,
brighter elevated blue surfaces, cool white, electric cyan/aqua, vivid violet, and
restrained football green. Semantic text roles preserve primary > supporting >
context hierarchy and high contrast.

Procedural composition includes touchlines, halfway line, center circle, penalty
areas, goal geometry, corner arcs, tactical/data grid, elevated surfaces, shadows,
accents, and a minimal football with trajectory. Crests preserve original RGBA
colors and aspect ratio inside restrained surface containers. There is no broadcast
footage, stock imagery, team photography, or browser rendering.

Team-specific signals use one smaller crest only when structured signal `team`
exactly matches a match team. Neutral or insufficiently structured markets show
both; label text is never parsed to guess association.

Text is measured, wrapped, and reduced within the global vertical-social safe frame.
Crests, team names, probability, CTA, and their small entrance transforms remain in
that safe region.

## Kickoff presentation context

Canonical timezone-aware ISO kickoff remains unchanged in `content.v1`. Rendering
uses `RenderPresentationContext(timezone="UTC")` by default and `zoneinfo.ZoneInfo`
for an explicitly supplied IANA timezone. Video text is concise and unambiguous:
`1 Sep • 18:30 UTC`, or `1 Sep • 21:30 Kyiv` with `Europe/Kyiv`. Raw ISO, numeric-only
dates, raw offsets, machine/venue timezone inference, and relative words such as
“tonight” are excluded.

## Frames, media validation, and artifacts

FC-005B generates every 1080×1920 frame at 30 fps. One render-local `FrameRenderer`
caches the procedural background, decoded crests, fonts, and fitted layout; no
mutable state crosses attempts. Frames use an OS temporary directory removed on
success or failure. Ordinary outputs retain the relative
`artifacts/content/renders/YYYY/MM/` contract; review demos are copied to the
Git-ignored `artifacts/content/demo/` directory.

The media boundary uses argument-list subprocess calls, `shell=False`, bounded
timeouts, disabled interactive input, local-file protocol whitelist, fixed frame
names, and an exact frame limit. FFmpeg emits silent H.264, 1080×1920, 30 fps,
`yuv420p` MP4. ffprobe validates dimensions, codec, rate, pixel format, zero audio,
and duration within the existing 2 ms tolerance. Metadata and streaming SHA-256 are
persisted only after validation; failure removes partial output and leaves the item
rerenderable.

FC-005B contains no audio, TTS, music, sound effects, or word-timed captions.
