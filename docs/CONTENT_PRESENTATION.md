# Magicscore Show Identity System

## One brand, six shows

FC-007A.1 adds an immutable presentation registry keyed by canonical content format.
It does not add format-specific rendering engines:

```text
ContentFormatDefinition
        ↓ canonical content_type
FormatPresentationProfile
   ├─ VisualTheme
   ├─ MotionProfile
   └─ MusicTheme
        ↓
shared Pillow motion renderer + shared narration/caption/audio finisher
```

The shared brand core remains the MAGICSCORE wordmark, DejaVu Sans typography
family, 1080x1920/30 fps canvas, untouched canonical crests, safe grid, caption
style, smooth deterministic motion, H.264/yuv420p video, and Chatterbox narration.
Only trusted application definitions can select presentation controls; content.v1
cannot provide colors, filter graphs, or music synthesis instructions.

## Typed profiles

`VisualTheme` owns validated RGB tokens for backgrounds, surfaces, text, lines,
side anchors, semantic outcomes, glow, and shadow. Construction verifies readable
core text/surface contrast. Every format has a unique palette, background style,
and surface style.

`MotionProfile` varies a bounded set of controls consumed by the existing absolute-
time algorithms: camera range, drift, sweep speed, light intensity, grid/pitch
opacity, decorative density, panel direction, transition family, and intro motif.
It does not expose a general animation language.

`MusicTheme` is a selection policy. It pins a distinct asset slot, mood, target BPM
range, energy, mix/duck gains, and fades. It does not contain a URL, filename, or
FFmpeg filter supplied by content payloads.

## Show identities

- Prediction of the Day retains the dark midnight/cyan/violet neon-analytics
  system, moving data/pitch layers, probability pulse, and an electronic/technology
  stock-music slot.
- Match Preview uses royal/cobalt blue, warm stadium gold, procedural floodlight
  cones and horizon geometry, broader cinematic motion, and a cinematic anticipation
  stock-music slot.
- Stat Battle is a high-key ice-white comparison lab with cobalt/coral split
  anchoring, rulers/grid, opposing bar movement, precise panel motion, and a light
  clean technical/data stock-music slot. It is not presented as a probability screen.
- Post-match Review uses graphite, cream, crimson, scoreboard bands, restrained
  outcome accents, heavier result wipes, and a darker sports-recap/newsroom slot.
- Weekend Radar is a football TV guide/event poster: deep forest and dark teal
  schedule surfaces, bright chartreuse, warm ivory, and electric orange. Its
  procedural calendar grid, date blocks, ticket-strip stack, and
  `fixture_card_stack` motion make the #5 → #1 listing continuous rather than five
  Prediction videos joined together. The #1 card receives the strongest orange
  rank treatment and a distinct top-fixture label.
- Round in 60 is a Saturday-results sports-broadcast package: midnight charcoal,
  broadcast green, bright white, scoreboard amber, and restrained red. Procedural
  scoreboard grids, pitch geometry, result ribbons, and `scoreboard_roll` motion
  carry aggregate numbers into readable five-row result pages and factual result
  highlights.

No crest pixels are recolored and themes are not derived from crest colors.

## Approved stock music and copyright policy

Production rendering requires an explicit `stock-music.v1` local manifest and an
approved file for every format slot. `StockMusicAsset` records internal key, title,
creator, Pixabay or Mixkit provider, source and license pages, acquisition date,
safe relative path, source SHA-256, duration, sample rate, usage approval, and
intended formats. Optional `content_id_registered` records the provider page's
informational Content ID status. Resolution fails closed on missing entry, unapproved use, wrong
format, missing file, unsafe path, or hash mismatch. It never downloads a track.

The approved source is locally resampled to 48 kHz mono, faded, repeated only if
needed, and trimmed to exact video duration behind `MusicBed`. A decoded window
that reaches full PCM scale receives a deterministic 0.95 headroom gain before the
normal conservative format mix. The render manifest
pins both the original approved asset SHA/license provenance and prepared-bed SHA.
Tracks must be manually reviewed under the license terms current at acquisition;
no YouTube rip, Spotify/TikTok extraction, unclear “royalty free” upload, or
unverified pack is accepted.

The deterministic procedural generator remains only as an explicitly opted-in
prototype/test backend. Its source type is `procedural_prototype`, and fake-voice
outputs are marked non-production. It is not a fallback when approved stock music
is absent.

## Local ingestion slots

The human reviewer supplies distinct audio files and completes
`content_engine/assets/stock_music_manifest.example.json`. The production manifest
is placed at `artifacts/content/music/approved/manifest.json` by default, with files
at the safe relative paths declared inside it. Required keys are:

| Canonical format | Internal asset key | Selection character |
| --- | --- | --- |
| `prediction_of_day` | `prediction-stock-v1` | electronic, technological, energetic |
| `match_preview` | `match-preview-stock-v1` | cinematic football anticipation |
| `stat_battle` | `stat-battle-stock-v1` | clean technical/data groove |
| `post_match_recap` | `post-match-stock-v1` | sports recap/newsroom, darker beat |
| `weekend_radar` | `weekend-radar-stock-v1` | upbeat sports guide, weekend anticipation, energetic but not cinematic trailer, 100–110 BPM |
| `round_in_60` | `round-in-60-stock-v1` | confident sports-broadcast recap, slightly dramatic but not epic trailer, 95–110 BPM |

The unpopulated Weekend Radar path is
`artifacts/content/music/stock/weekend-radar-track.mp3`. Production resolution
fails closed until a human reviews the license and track, fills the manifest entry,
and marks it approved. Prototype FakeTTS rendering may explicitly opt into the
existing procedural non-production bed; it never becomes a production fallback.

The unpopulated Round in 60 path is
`artifacts/content/music/stock/round-in-60-track.mp3`. It has the same fail-closed
human review, license, manifest, and approval requirements. Its procedural bed is
prototype-only.

Every entry must include the exact track page (not a search page), exact creator and
title displayed there, provider, current license name and license page, local
acquisition date, measured source SHA-256/duration/sample rate, `usage_approved=true`,
and only its intended canonical format. Approved format tracks must have distinct
hashes.

## Voice mix and ducking

Narration remains primary. The existing phrase synthesis first creates an exact
48 kHz mono voice timeline. One approved music bed is prepared for the complete visual
duration, then a deterministic cue-window envelope lowers music during every
measured narration cue. A 160 ms smooth attack begins before speech and a 520 ms
release allows the bed to rise gently in intentional gaps. Conservative fixed gains
prevent clipping; output stays exact-duration mono PCM before the existing AAC mux.
Music fades in and out within the visual boundary.

The final stable JSON manifest records visual and motion identifiers plus music
theme/selection policy, stock asset title/creator/provider/source/license pages,
acquisition date, approval, original SHA-256, prepared SHA-256, duration, gains,
fade policy, and ducking details. It contains no absolute paths.

## Review boundary

Automated tests prove registration, RGB validity, core contrast, distinct identifiers
asset validation, deterministic prototype PCM, duration, sample rate, ducking
envelope, and clipping limits. Track selection and subjective visual/music approval
remain human product decisions.
