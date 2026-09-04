# Magicscore Daily Content Planner

## Boundary

CP-002 is an offline application-service layer downstream of persisted content and
completed render metadata:

```text
persisted ContentItem
        ↓
completed ContentRender | GraphicRender | CarouselRender
        ↓
build_daily_content_plan(...)
        ↓
DailyContentPlan → ordered DailyContentPlanItem
        ↓
exact CP-001 PublicationJob drafts
```

The planner does not call opportunity selectors, generators, prediction inference,
renderers, providers, LLMs, social networks, email, or Telegram. A content item with
no valid completed artifact is unavailable. It creates no substitute content and a
partial or empty plan is a valid result.

## V1 editorial policy

`DailyContentPolicyV1` is immutable application code, versioned `v1`. It is not an
editable database rules engine. Its initial local-time slots are implementation
defaults, not empirically optimized times:

| Slot | Local time | Maximum selections | Preferred content | Fanout |
| --- | ---: | ---: | --- | --- |
| `morning_video` | 09:00 | 1 | Prediction of the Day, Match Preview, Stat Battle, Post-match Review, Weekend Radar, Round in 60 | Instagram Reel, Facebook Reel, TikTok Video, YouTube Short |
| `afternoon_single_image` | 14:00 | 1 | Prediction Card, Match Preview Card, Stat Battle Card | Instagram Feed, Facebook Feed |
| `evening_carousel` | 19:00 | 1 | Weekend Radar, Round Results | Instagram Carousel |

One selected artifact may therefore create several destination intents. Those plan
items share one deterministic `selection_group_key`; they are one editorial
selection, not several stories. The planner does not create an empty job to meet a
quota.

## Planning timezone and slot staleness

`CONTENT_PLANNING_TIMEZONE` is the single setting for the V1 planning timezone and
defaults to `Europe/Kyiv`, consistent with the established presentation policy.
The plan stores the exact IANA name. Plan identity is:

```text
daily-content-plan:<YYYY-MM-DD>:<IANA timezone>:v1
```

Every intended time is timezone-aware and must fall on the plan's local calendar
date. If `now` is at or after a slot time, V1 omits that slot. It does not shift the
slot or create a time in the past.

## Temporal eligibility

The planner reads only existing structured/canonical timing:

- Prediction of the Day, Match Preview, and Stat Battle require a canonical match
  still normalized as scheduled. The structured `match.id` and `match.kickoff_at`
  must match `primary_match`, and the planned time must be at least two hours before
  canonical kickoff.
- Post-match Review requires a canonical match normalized as finished, matching
  structured match identity/kickoff, and a planned time no more than 36 hours after
  kickoff.
- Weekend Radar requires its persisted timezone to equal the planning timezone and
  its persisted `weekend_start <= planned time < weekend_end`.
- Round Results reads only persisted `round_in_60.result_matches[].kickoff` values.
  Its planned time must be from zero through 36 hours after the latest stored result
  kickoff. Planning never queries or recomputes `RoundFacts`.

The two-hour pre-match lead and 36-hour freshness horizon are conservative V1
product defaults. Exact match completion time is not persisted. Consequently,
Post-match Review and Round Results deliberately use kickoff as the safest available
structured lower-bound timing source; their effective post-final-whistle window is
shorter than 36 hours for normally played matches.

## Artifact discovery and exact selection

Discovery uses the CP-001 publication validator:

- video: a successful, complete, usable vertical `ContentRender`;
- single image: a complete `POST` `GraphicRender`; and
- carousel: a complete `CarouselRender` with a valid manifest and complete ordered
  slide rows.

For one content item and media family, candidates order by persisted render
`created_at` descending and database ID descending. The first artifact satisfying
the full CP-001 contract wins. Renderer name/version must be present through that
contract. Filesystem modification time is never used. The resulting PublicationJob
pins the exact artifact row and fingerprint. A newer render created later cannot
alter an existing plan.

## Candidate ordering and reasons

Within a slot, candidates order deterministically by:

1. the slot's declared content-type priority;
2. smallest kickoff lead for pre-match content, or smallest age for fresh
   post-match/round/window content;
3. newest `ContentItem.created_at`;
4. `ContentItem.content_key` ascending;
5. newest artifact `created_at`; and
6. artifact database ID descending.

The stored machine-readable reason is one of the actually implemented codes:
`DAILY_PREDICTION`, `PRE_MATCH_PRIORITY`, `RECENT_POST_MATCH`, `WEEKEND_RADAR`,
`ROUND_RECAP`, or `FALLBACK_AVAILABLE_CONTENT`. No prose or LLM explanation is
generated.

## Diversity

V1 prefers at most one primary single-match story for a canonical Match across the
day's editorial selections. Before filling a later slot, it filters out matches
already selected when a valid different-match candidate exists. If no diverse
candidate exists, the best valid same-match candidate may fill the slot and receives
`FALLBACK_AVAILABLE_CONTENT`. Weekend Radar and Round Results are explicit
multi-match editorial products and are outside this single-match rule. Destination
fanout of one selected artifact never consumes additional diversity capacity.

## Plan persistence and lifecycle

`DailyContentPlan` stores logical identity, local planning date, IANA timezone,
policy version, lifecycle status, and audit timestamps. Its database constraint
allows one row per date/timezone/policy and `plan_key` is also unique.

`DailyContentPlanItem` stores ordered zero-based position, logical slot,
cross-destination selection group, intended time, governed rationale, and a protected
one-to-one reference to the authoritative PublicationJob. Artifact, media,
ContentItem, destination, placement, and caption identity remain on PublicationJob
and are not duplicated.

CP-002 owns planning and finalization; CP-003 adds the terminal human-review state:

```text
DRAFT → READY_FOR_REVIEW → REVIEWED
   └──→ CANCELLED
```

New plans are drafts. Repeating `build_daily_content_plan(...)` returns the existing
logical plan and items; it does not silently rebuild a draft or a finalized plan.
CP-002 exposes no automatic regeneration operation. A cancelled plan cannot be
finalized. CP-003 keeps a plan ready for review while any editorial selection is
pending, then records `REVIEWED` and `reviewed_at` after every selection group has a
uniform scheduled or cancelled decision. Reviewed and cancelled plans are terminal.

## Existing intent and idempotency behavior

CP-001 remains the final uniqueness guard for exact artifact, destination, and
placement. The planner reuses an equivalent unattached DRAFT or READY_FOR_REVIEW
job. A job already attached to another daily plan, or already approved, scheduled,
publishing, published, failed, or cancelled makes that exact destination intent
unavailable. In particular, a successfully published exact destination is not shown
as a new plan item. Another eligible artifact may fill the slot; a partially covered
fanout may contain only the still-available destinations.

The complete planner build is transactional. Repeating the same date, timezone, and
policy request returns the same plan, plan items, and PublicationJobs without adding
rows.

## Planned time versus approved schedule

`DailyContentPlanItem.scheduled_for` is editorial intent only. CP-002 never calls
`schedule_publication_job()` and leaves `PublicationJob.scheduled_for` null. This is
required because CP-001 permits scheduling only after explicit human approval.
CP-003 governs the transfer: after temporal and fingerprint revalidation, its atomic
approval service calls CP-001 approval and then scheduling for every destination in
the selection group. Time edits before approval remain plan-item intent only.

## Finalization and human approval

`finalize_daily_content_plan(plan, now=...)` accepts only a DRAFT plan. Before any
transition it verifies every intended time is still future, every content item is
still temporally eligible, every job remains inside DRAFT/READY_FOR_REVIEW, and every
pinned CP-001 fingerprint remains unchanged. It then submits DRAFT jobs to
READY_FOR_REVIEW and moves the plan to READY_FOR_REVIEW atomically.

Finalization never calls `approve_publication_job()`, never sets `approved_at`, never
schedules a job, and never publishes. CP-003 owns the downstream staff-only human
review queue, grouped approval/rejection, caption/time editing, and plan completion.
See [Internal Content Review Queue](CONTENT_REVIEW_QUEUE.md).

## Bounded reads

V1 considers at most 250 ContentItems created in the preceding 30 days. It loads at
most 1,000 persisted artifacts per media-family query, uses `select_related` for the
canonical primary match, prefetches carousel slides, and bulk-loads existing
publication intents. Older or over-bound rows are conservatively unavailable for
that planning run; the planner never scans the unlimited ContentItem history.

## Future milestones

- CP-004 — Platform Adapter Foundation
- CP-005 — Scheduler / Worker / Retry
- VS-001 — Unified Visual System
