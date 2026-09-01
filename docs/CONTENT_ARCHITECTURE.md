# Magicscore Content Engine Architecture

## Purpose and boundary

FC-001 establishes a durable, provider-neutral foundation for automated Magicscore
football content. The `content_engine` Django application owns content definitions,
render-attempt metadata, publication-job metadata, validation, and orchestration
boundaries. It does not render media, generate scripts, call language or speech
models, contact social platforms, collect football data, or execute predictions.

The dependency direction is downstream-only:

```text
football (canonical entities)
        ↓
predictions (persisted internal snapshots and official selection)
        ↓
content_engine (content provenance and workflow persistence)
        ↓
renderer (future)
        ↓
publication adapters (future)
```

`football` remains the canonical football domain. `predictions` remains the owner of
prediction execution, persistence, and official publication selection. The Content
Engine reads those layers; it never becomes a football data source or prediction
engine.

## Canonical identity and provenance

`ContentItem.content_key` is the stable application identity supplied by its caller.
It is independent of database primary keys, filenames, provider fixture IDs, and
social post IDs. Future opportunity selection may define deterministic keys without
changing this persistence contract.

A content item may reference:

- `primary_match`: nullable `PROTECT` foreign key to canonical `football.Match`;
- `prediction_snapshot`: nullable `PROTECT` foreign key to the exact immutable
  `predictions.PredictionSnapshot` used to make the content.

Both are nullable because daily collections and broader data stories may not have a
single primary match, and not every content type uses a prediction. When both are
present, the snapshot must belong to the primary match. Provider IDs, raw provider
responses, `ApiFootballPredictionSnapshot`, and `ProspectiveBet` are not content
provenance.

The snapshot reference is deliberately direct. `PredictionPublication` is a mutable
pointer to the currently official snapshot; it is not historical prediction
identity. If that pointer later selects a replacement, existing content continues to
identify the exact earlier snapshot from which it was generated.

Draft content can be edited. Source match and prediction identity are provenance,
however, and must not silently change after rendering begins. The model rejects a
source change once a render attempt exists or the stored item has entered a
rendering-or-later lifecycle state. Renderer outputs are separate rows rather than
mutable fields on `ContentItem`. Bulk database operations can bypass Django model
validation and are not an authorized content workflow.

## Official-prediction-only rule

Prediction-backed creation follows one path:

```text
canonical football.Match
        ↓
predictions.services.snapshots.get_official_prediction_snapshot
        ↓
exact persisted PredictionSnapshot reference
        ↓
validated ContentItem
```

The service does not query `PredictionPublication` itself; it reuses the established
prediction application/service boundary. When no official snapshot exists, it raises
the controlled `OfficialPredictionUnavailable` domain exception and writes nothing.
It never falls back to API-Football predictions, betting records, other unpublished
snapshots, or on-demand inference.

## ContentItem lifecycle

`ContentItem` represents a planned or generated content artifact, not an MP4 or
other binary. Its initial content types are match preview, prediction of the day,
post-match recap, stat battle, daily top matches, and data story.

The lifecycle is:

```text
draft → ready → rendering → rendered → approved → queued → published
  └──────────────────────→ failed
published or inactive content → archived
```

FC-001 persists explicit states but intentionally does not implement a general state
machine. Later orchestration tasks may narrow valid transitions without redefining
the stored machine values.

`language` defaults to `en` for the initial English-language international audience.
Additional languages can be added later without introducing translation services or
a locale subsystem in FC-001.

`title`, `hook`, and `script_text` may be blank for drafts. `structured_payload` is a
JSON object for content-specific structured state. Arrays, scalar values, booleans,
and null are rejected. Its explicit version is `content.v1`; future payload schemas
must receive new versions rather than silently changing existing semantics. FC-001
does not define the detailed match-preview schema.

## ContentRender lifecycle

Each `ContentRender` is an independent attempt or output linked to one content item
with `PROTECT`. Multiple attempts preserve renderer history:

```text
ContentItem
  ├── ContentRender v1
  ├── ContentRender v2
  └── ContentRender v3
```

The initial render type is `vertical_video`. Attempt states are queued, rendering,
succeeded, failed, and cancelled; they are independent of `ContentItem.status`.
Width, height, FPS, duration, renderer identity, timestamps, errors, relative artifact
path, and SHA-256 are metadata only. FC-001 does not require a file and does not
calculate hashes. Absolute paths, parent traversal, binary media, and base64 content
are not stored. Future renderers should write a relative logical value such as
`renders/2026/09/abc123.mp4` only after producing an artifact.

## PublicationJob lifecycle

Each `PublicationJob` is one idempotent publication intent or attempt for one
successful `ContentRender`, linked with `PROTECT`. Its caller supplies a unique
`publication_key`; an external post ID is outcome metadata, not internal identity.

Initial platforms are YouTube Shorts, Instagram Reels, TikTok, and Facebook Reels.
States are draft, queued, publishing, published, failed, and cancelled. Attempt count
is nonnegative, and `published_at` is accepted only for the published state (and is
required by it). External URL and post ID can remain blank before publication.

These rows never store API keys, OAuth access or refresh tokens, passwords, client
secrets, or provider credentials. Future adapters must obtain credentials from
environment/configuration and must keep secret material out of persistence and logs.

## Future renderer and publisher boundary

FC-001 stops at validated persistence. A future renderer may read a versioned
`ContentItem`, produce an artifact outside PostgreSQL, and update a specific render
attempt. A future publication worker may select queued jobs and delegate to a
platform adapter. Adapters must not reach backward into provider collection or
prediction execution, and platform-specific protocol details must remain outside
the durable content models.

There is no task queue, scheduler, retry worker, FFmpeg integration, image/audio
generation, TTS, LLM client, OAuth setup, browser automation, or social API in
FC-001.

## Directional FC roadmap

1. FC-001 Content Engine Foundation
2. FC-002 Content Opportunity Selector
3. FC-003 Structured Script Generator
4. FC-004 Vertical Video Renderer
5. FC-005 Magicscore Motion Design System
6. FC-006 Voiceover + Captions
7. FC-007 Render Pipeline
8. FC-008 Publication Queue
9. FC-009 Social Platform Adapters
10. FC-010 Content Analytics Feedback Loop

This sequence is directional, not an immutable contract. Each task must preserve the
canonical-football, official-prediction, provenance, secret, and external-service
boundaries above.

