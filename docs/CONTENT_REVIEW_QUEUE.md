# Magicscore Internal Content Review Queue

## Boundary and access

CP-003 adds a server-rendered operational review surface under
`/internal/content/review/`. Every queue, plan, artifact, and write view is protected
by Django's `staff_member_required` convention. Anonymous and authenticated
non-staff users are redirected to the existing Django admin login. The feature uses
the existing session, authentication, messages, and CSRF middleware; it does not
add tokens, API keys, or a second authentication system.

The internal routes are separate from the consumer `/api/v1/` namespace. All state
changes use CSRF-protected POST requests followed by a redirect. GET requests never
approve, reject, edit, or schedule content.

## Grouped editorial review

`DailyContentPlanItem.selection_group_key` is the grouping authority. One persisted
editorial artifact fanned out to Instagram, Facebook, TikTok, and YouTube is shown
as one review card with four destination/placement badges. It is approved or
rejected as one human decision, even though each destination remains an independent
CP-001 `PublicationJob` for later delivery and idempotency.

The queue contains only bounded, paginated `READY_FOR_REVIEW` plans, newest planning
date first. Each row reports editorial selection count, destination job count,
review progress, pending decisions, and planned slots. Plan detail uses immutable
presentation DTOs and preloads jobs, artifact relations, and carousel slides rather
than branching over persistence internals in the template.

## Exact pinned artifact preview

Review never renders, regenerates, discovers, or substitutes media. Preview routes
accept only a persisted `PublicationJob` ID and, for a carousel, a numeric persisted
slide position. The server:

1. requires a staff session;
2. loads a job attached to a `DailyContentPlanItem`;
3. revalidates its CP-001 artifact fingerprint contract;
4. maps carousel positions through ordered `CarouselSlideRender` rows;
5. resolves the persisted logical path beneath `settings.BASE_DIR`;
6. rejects an escaped or missing resolved file; and
7. serves the file inline with `FileResponse`, a fixed media type, private/no-store
   caching, and content sniffing disabled.

There is no query-string or browser-supplied filesystem path. CP-001's persisted
fingerprint remains authoritative; CP-003 deliberately does not hash a large video
on every HTTP request. File existence is verified when the preview is requested.
Video uses native HTML5 controls, a single image is shown inline, and persisted
carousel slides are presented in ordered horizontal scroll/snap form for desktop
and touch screens.

## Caption and intended-time editing

Before a selection is decided, staff may edit its caption. The governed service
requires non-empty text, rejects unsupported control characters, enforces a
5,000-character operational maximum, and writes the same exact caption to every
still-reviewable destination job. It does not add hashtags, rewrite text, or call an
LLM. Once CP-001 approval locks publication identity, caption editing fails closed.

Staff may also edit the intended local publication time before approval. An HTML
local datetime is interpreted in the plan's persisted IANA timezone, with ambiguous
or nonexistent daylight-saving times rejected. The review service requires an aware
future instant on the plan's local date and calls the CP-002 V1 temporal validator
for every group item. Editing changes only each `DailyContentPlanItem.scheduled_for`;
it does not prematurely set `PublicationJob.scheduled_for`.

## Approval and scheduling

Group approval is one outer database transaction. Before changing any row it locks
the plan, items, and destination jobs, then validates every destination's exact
pinned artifact, intended future time, and CP-002 temporal eligibility. Only after
all validations pass does it call the existing CP-001 services in order:

```text
approve_publication_job(...)
        ↓
schedule_publication_job(..., scheduled_for=plan_item.scheduled_for)
```

The result for every destination is `SCHEDULED`, with `approved_at` and the actual
`PublicationJob.scheduled_for` populated. Any failure rolls the complete group back.
Retries and double taps return an already-decided result without creating jobs or
changing the schedule.

`APPROVE ALL` first validates every remaining reviewable group and only then applies
all approval/scheduling transitions in one transaction. A failure anywhere leaves
the complete plan unchanged. Already scheduled or cancelled groups are retained.
An empty plan can be completed through the same controlled plan action without
creating a job.

## Rejection and completion

Rejecting a selection calls CP-001 `cancel_publication_job(...)` for every pending
destination in the group, atomically. Content, render artifacts, plan items, and jobs
remain as audit records. CP-003 uses the governed `CANCELLED` publication outcome;
it does not add a duplicate cosmetic rejected state.

A plan stays `READY_FOR_REVIEW` while any group is pending. When every group is
uniformly `SCHEDULED` or uniformly `CANCELLED`, the plan transitions to `REVIEWED`
and records `reviewed_at`. `REVIEWED` and `CANCELLED` are terminal plan states.
Opposite decisions after scheduling/cancellation fail safely, while exact repeated
actions are harmless no-ops.

## Delivery boundary

CP-003 makes no provider, platform, OAuth, email, Telegram, LLM, TTS, or image
generation request. It never enters `PUBLISHING` or `PUBLISHED` and never invokes a
platform adapter. The governed pipeline is now:

```text
persisted content and completed artifacts
        ↓
DailyContentPlan grouped editorial intent
        ↓
READY_FOR_REVIEW
        ↓ staff preview / edit / approve or reject
SCHEDULED PublicationJob or CANCELLED audit outcome
        ↓
CP-005 due selection, claim, and durable attempt
        ↓
CP-004 explicitly configured adapter boundary
        ↓
CP-005 success, retry, terminal failure, or uncertain recovery
```

CP-004 consumes only the exact scheduled CP-001 package and does not alter review
or scheduling behavior. Its explicitly injected recording adapter supports offline
tests; no fake or live adapter is registered by default. See
[Platform Adapter Foundation](CONTENT_PLATFORM_ADAPTERS.md).

CP-005 consumes the scheduled jobs as independent destination delivery units. The
group-atomic review decision does not create a distributed publication transaction:
one destination may become `RETRY_WAIT` or `FAILED` while successful siblings stay
`PUBLISHED`. See [Publication Delivery Worker](CONTENT_DELIVERY_WORKER.md).

Future milestones, not implemented here:

- Live platform integrations through the CP-004 contract
- VS-001 — Unified Visual System
