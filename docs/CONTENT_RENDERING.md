# Magicscore Vertical Content Rendering

## Boundary and identity

FC-005 evolves the FC-004 renderer only at the presentation layer. Its input remains
one persisted `READY` `ContentItem` whose item and structured payload versions are
both `content.v1`. It never reconstructs or changes match selection, signal
selection, probabilities, supporting signals, narrative text, or CTA. It imports no
football, prediction, collector, provider, LLM, or social client.

The pipeline is:

```text
content.v1
    ↓ validation
immutable Scene / Timeline
    ↓ pure absolute-time choreography
SceneMotionState per frame
    ↓ local Pillow composition
consecutive PNG frames
    ↓ controlled FFmpeg
silent validated MP4
```

Every new attempt persists `renderer_name=magicscore_vertical` and
`renderer_version=fc005.v1`. Existing `fc004.v1` attempts and artifacts remain
historical. A caller-supplied render key is still the idempotency identity; retries
receive a new key.

## Immutable timeline and absolute frame time

FC-005 preserves the FC-004 scene types, ordering, and durations. A prediction-free
Match Preview remains exactly 16 seconds. Prediction videos remain 15–21 seconds,
depending on whether zero, one, or two supporting signals exist.

Motion never advances mutable animation state. For each frame the renderer derives:

```text
integer frame_index
    ↓ timestamp_ms = frame_index × 1000 / 30
half-open scene ownership [start_ms, end_ms)
    ↓ scene-local timestamp
pure SceneMotionState
```

Frame timestamps use exact rational arithmetic. A timeline must align to the 30 fps
frame grid; 16,000 ms therefore produces exactly 480 frames. A frame at a scene
boundary belongs to the new scene, so no boundary frame is duplicated or omitted.
The last valid frame timestamp is strictly less than the timeline end.

## Motion tokens and easing

`content_engine.rendering.motion` is the single motion configuration boundary. It
owns semantic fast, normal, and slow durations, text and bar reveal durations,
stagger, transition duration, transition policy, and easing roles. Durations are not
scattered through scene composition.

The pure easing set is `linear`, `ease_out_cubic`, `ease_in_out_cubic`, and the
small exit curve used by `EASE_EXIT`. Inputs must be finite numbers in `0..1`; invalid
inputs fail explicitly. Endpoints are exact and outputs remain bounded.

`SceneMotionState` contains opacity, translation, scale, staged element progress,
accent progress, the current probability bar value, and the current whole-number
percentage. It depends only on the immutable scene and its absolute local time.
There is no clock, randomness, particle generator, or global mutable cache.

## Choreography and hierarchy

Transitions are restrained and deterministic by `SceneType`:

| Scene | Transition / emphasis |
| --- | --- |
| brand intro | slide-up and fade |
| match title | soft lateral |
| primary signal | emphasis rise |
| supporting signal | softer lateral |
| match context | slide-up and fade |
| CTA | understated fade/rise |

The brand intro reveals the runtime `MAGICSCORE` wordmark with a short upward move,
opacity, an expanding accent line, and the stored hook. The match scene stages the
home team, divider, away team, and stored tournament/kickoff context in sequence.
The primary signal stages market eyebrow, signal label, large percentage, metric
label, and probability bar. Supporting signals use smaller typography and a calmer
accent so the hierarchy remains primary > supporting > context. The CTA card rises
and fades, then reveals its accent and stored CTA text without bounce or flash.

The animated probability bar is presentation only. Its current value is
`payload_probability × eased_reveal` and can never exceed the stored probability.
Its completed width is derived directly from the original decimal. The optional
whole percentage count-up never exceeds, and finishes exactly at, the existing
deterministic half-up `probability_percentage()` value.

## Visual system, typography, and safe zones

`content_engine.rendering.design` owns dark-first color roles and semantic
typography roles for brand, eyebrow, headline, team, probability, metric,
supporting, body, CTA, and footer. Composition adds only local procedural depth:
dark gradient bands, low-contrast pitch/data geometry, elevated surfaces, soft
borders, shadows, and accent lines. There are no external images, logos, stock
assets, footage, or browser rendering.

Text is measured, wrapped, and reduced inside role-specific bounds. Long team,
tournament, and market labels use the same fitting system while motion offsets stay
inside the global vertical-social safe frame. Entrance transforms are small local
translations; settled text never escapes its safe layout box.

## Frame generation and performance

FC-005 deliberately generates the complete 30 fps sequence. This is simpler and
more auditable than mixing static holds with transition fragments, and it gives each
frame one exact timeline identity. A 16–21 second video creates 480–630 temporary
PNGs. One render-call-local `FrameRenderer` caches the procedural background, font
objects, and fitted text/layout results. It performs no repeated font discovery per
frame and exposes no global mutable cache.

The sequence lives in an operating-system temporary directory and is removed on
success or failure. Only the MP4 artifact remains. Human-review demos are copied to
the Git-ignored `artifacts/content/demo/` directory; ordinary render artifacts use
the existing relative `artifacts/content/renders/YYYY/MM/` contract.

## FFmpeg, duration, and validation

The media boundary still uses argument-list `subprocess.run`, `shell=False`, bounded
timeouts, disabled interactive input, a local-file protocol whitelist, fixed local
PNG naming, and no arbitrary command fragments. The encoder consumes the consecutive
`frame-%06d.png` sequence, supplies an exact frame limit, and emits H.264,
1080×1920, 30 fps, `yuv420p`, silent MP4. It never adds a duplicated final hold
frame.

ffprobe validation requires the exact dimensions, codec, frame rate, pixel format,
zero audio streams, and duration equal to the immutable timeline within a 2 ms probe
tolerance. The renderer persists the probed duration and streaming SHA-256 only
after all validation succeeds. Failure removes partial output and leaves the item
safely rerenderable.

FC-005 still contains no audio, TTS, music, sound effects, or word-timed captions.
Those concerns remain reserved for FC-006 as a separate downstream layer.
