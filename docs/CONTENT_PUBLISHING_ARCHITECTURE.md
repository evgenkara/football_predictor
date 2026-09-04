# Magicscore Content Publishing Queue

## Scope and publication boundary

CP-001 extends the existing `content_engine.PublicationJob`; it does not create a
second queue. The internal flow is:

```text
ContentItem
    ↓
exact persisted ContentRender | GraphicRender | CarouselRender
    ↓
Daily Content Planner (optional editorial orchestration)
    ↓
DailyContentPlan → ordered DailyContentPlanItem
    ↓
PublicationJob (destination, placement, caption, idempotency identity)
    ↓
human review and explicit approval
    ↓
optional timezone-aware schedule
    ↓
CP-005 due selection → claim → STARTED DeliveryAttempt
    ↓
PublicationPackage (CP-001 authority)
    ↓
CP-004 PlatformAdapterRegistry → explicitly injected PlatformAdapter
    ↓
AdapterDeliveryResult → CP-005 token-guarded finalization
```

**NO SOCIAL NETWORK API IS IMPLEMENTED BY CP-001.** There are no credentials,
OAuth flows, webhooks, workers, cron jobs, provider request objects, or network
calls in this boundary. CP-001 never publishes a post. Future adapters may consume
the package but must remain downstream of this service and must not query football
providers, prediction execution, or renderers.

CP-001 also adds no video or graphic format. Visual presentation remains frozen
until the separate VS-001 milestone.

CP-002 adds the deterministic daily editorial orchestration described in
[Daily Content Planner](DAILY_CONTENT_PLANNER.md). It selects only already persisted,
already rendered content and creates or reuses CP-001 DRAFT jobs. Its plan-item time
is intended editorial time, not an approved PublicationJob schedule. Finalization
moves the plan and its jobs only to READY_FOR_REVIEW; it never approves, schedules,
or sends them.

CP-003 adds the staff-only application and presentation layer described in
[Internal Content Review Queue](CONTENT_REVIEW_QUEUE.md). It presents one editorial
card per `selection_group_key`, previews only the exact pinned artifact, and uses the
CP-001 services for atomic group approval, scheduling, and cancellation. Approval
copies the CP-002 intended time into each approved `PublicationJob.scheduled_for`.
It contains no delivery adapter and never enters publishing or published states.

CP-004 adds the transport-neutral, no-network adapter foundation described in
[Platform Adapter Foundation](CONTENT_PLATFORM_ADAPTERS.md). It requires a
`SCHEDULED` job for delivery preparation, passes the exact CP-001 package to one
explicitly registered destination adapter, and returns an immutable delivery
result. It neither mutates publication state nor provides a default live or fake
production adapter. Worker state orchestration and retry remain CP-005 concerns.

CP-005 adds the durable worker described in
[Publication Delivery Worker](CONTENT_DELIVERY_WORKER.md). It selects bounded due
jobs, atomically claims one job and creates a `DeliveryAttempt`, invokes the CP-004
adapter outside the database lock, and finalizes success, retry, terminal failure,
or conservative uncertain delivery. It still provides no live platform adapter.

## Generate, preview, approve, publish

The mandatory safety workflow is:

```text
GENERATE → PREVIEW → APPROVE → PUBLISH
```

Creation always produces a draft. A caller must submit that draft for review and a
human action must call `approve_publication_job(...)` before it becomes publishable.
Draft and ready-for-review jobs cannot be packaged, scheduled, or sent. CP-001 has
no automatic approval path and no sending path.

Application callers use the governed services:

- `create_publication_job(...)`
- `replace_publication_artifact(...)` before approval only
- `submit_publication_job_for_review(...)`
- `approve_publication_job(...)`
- `schedule_publication_job(...)`
- `cancel_publication_job(...)`
- `build_publication_package(...)`

Direct field mutation and bulk updates are not supported publication workflows.
State-changing services lock the publication row and use database transactions.

## Artifact families and pinning

The explicit media kinds are:

| Media kind | Exact persistence authority | Package paths |
| --- | --- | --- |
| `video` | one successful `ContentRender` | its exact MP4 path |
| `single_image` | one complete `GraphicRender` | its exact PNG path |
| `carousel` | one complete `CarouselRender` | ordered persisted slide PNG paths |

Exactly one protected artifact foreign key is present on each job. Media kind is
stored explicitly and is never inferred from a filename. Publication never
rerenders, searches for a newer render, or reconstructs carousel order from
filenames.

At job creation, the service stores a SHA-256 fingerprint of the complete persisted
artifact identity and metadata. For a carousel this includes parent manifest
identity and every ordered slide's position, role, path, dimensions, hash, format,
and size. Approval, scheduling, and package construction recompute and compare the
fingerprint. A mutation after selection therefore fails closed. Selecting a
different artifact is an explicit service operation permitted only before approval.

### Video validation

A video must be a succeeded vertical-video `ContentRender` with renderer name and
version, dimensions, positive FPS and duration, completion time, a normalized path
under `artifacts/content/renders/`, and a lowercase SHA-256. Failed, cancelled,
queued, rendering, or incomplete attempts are not publishable.

### Graphic validation

A single image must have a persisted surface, governed dimensions, PNG format,
normalized local path under `artifacts/content/graphics/`, lowercase SHA-256,
positive byte size, and renderer name/version. The selected `GraphicRender` must
belong to the supplied `ContentItem`.

### Carousel validation

A carousel must have complete parent manifest metadata and a normalized
`manifest.json` path under `artifacts/content/graphics/`. Slide rows are read by
their persisted numeric position. Positions must equal the complete sequence
`0..slide_count-1`, row count must equal the parent count, and every slide must have
valid local PNG identity, dimensions, SHA-256, byte size, role, and format. Missing,
duplicate, gapped, unsafe, or incomplete slides fail closed.

## Lifecycle

The lifecycle is strict:

```text
DRAFT → READY_FOR_REVIEW → APPROVED → SCHEDULED
                                      ↓
                                 PUBLISHING
                                  ↓  ↘
                         RETRY_WAIT   PUBLISHED
                              ↓
                         PUBLISHING → FAILED
```

Cancellation is allowed from draft, ready-for-review, approved, or scheduled.
Published and cancelled jobs are terminal. CP-005 alone governs worker transitions
through `PUBLISHING` and `RETRY_WAIT`; a failed job is not automatically replayed.
An expired publishing claim becomes a terminal `uncertain_delivery` outcome rather
than returning to the schedule.

Invalid transitions fail validation. Important publication identity—including the
artifact reference and fingerprint, destination, placement, media kind, caption,
and idempotency key—becomes immutable at approval. Published jobs therefore cannot
silently change what or where they represented.

## Approval and scheduling

Approval is explicit and persists `approved_at`. CP-001 does not add an auth model
or approver identity dependency. A scheduled job must already be approved and must
have a timezone-aware `scheduled_for`. An approved job may remain unscheduled.
Rescheduling is allowed only while the job remains in the scheduled
pre-publication state. A naive datetime is always rejected.

## Destinations and placements

Destination and placement are separate provider-neutral fields. V1 supports only:

| Destination | Placement | Media kind |
| --- | --- | --- |
| Instagram | feed | single image |
| Instagram | carousel | carousel |
| Instagram | reel | video |
| Facebook | feed | single image |
| Facebook | reel | video |
| TikTok | video | video |
| YouTube | short | video |

This table models internal compatibility only; it does not claim live platform API
support. Unsupported destinations, placements, and media combinations fail closed.
The old combined `platform` field remains only to preserve historical FC-001 rows;
new CP-001 jobs use destination and placement as authority.

## Caption contract

No LLM is called. A caller may provide an explicit persisted caption. Otherwise the
service deterministically uses the persisted hook (falling back to title), the
persisted `structured_payload.cta.text`, and a restrained Magicscore reference when
the other text does not already include one. Empty captions and unsupported control
characters fail validation. No hashtags, facts, or promotional claims are invented.

## Idempotency

The service derives `publication_key` from V1 contract identity:

```text
content item + artifact family + exact artifact row + destination + placement
```

That key is exposed to adapters as `idempotency_key`. Conditional database uniqueness
also prevents more than one job for the same exact video, graphic, or carousel plus
destination and placement. Repeating creation returns the existing equivalent job;
a conflicting caption fails rather than mutating it. The same content may target a
different destination, and a different exact artifact may be selected explicitly
before approval.

Historical FC-001 rows retain their legacy combined `platform` value and original
publication key. Legacy queued, publishing, and failed rows are conservatively
migrated to ready-for-review, never inferred to have human approval. Already
published rows remain terminal audit records. CP-001 uniqueness constraints apply
to new rows (`platform` blank), avoiding deletion or rewriting of historical
intents.

## PublicationPackage

`build_publication_package(...)` returns an immutable provider-neutral value with:

- publication job and content item IDs;
- destination and placement;
- explicit media kind;
- the exact artifact path tuple;
- the manifest path for a carousel;
- persisted caption;
- optional scheduled time; and
- idempotency key.

The package is available only after approval, and artifact identity is revalidated
at build time. It contains no API credentials and no provider-specific request JSON.

## Adapter and failure boundary

CP-004 adapters accept the exact `PublicationPackage`, validate declared
destination/placement/media capabilities, and return an immutable
`AdapterDeliveryResult`. Adapter implementations must treat the idempotency key as
the logical delivery identity. CP-004 itself does not persist results or change job
state. CP-005 consumes that contract and owns attempt accounting, deterministic
backoff, leases, uncertain-delivery recovery, and governed result persistence.

Future milestones, not implemented here:

- Live platform integrations through the CP-004 contract

VS-001 — Magicscore Unified Visual System is a separate future concern. Its purpose
is to unify app, video, static, and carousel presentation around near-black
backgrounds, graphite surfaces, white primary typography, a lime primary accent,
restrained decoration, stronger whitespace, and one coherent brand language.
CP-001 through CP-003 do not implement or modify that visual system.
