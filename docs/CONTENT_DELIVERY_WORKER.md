# Magicscore Publication Delivery Worker

## Scope

CP-005 supplies the durable execution layer between an approved schedule and the
CP-004 adapter contract:

```text
SCHEDULED / RETRY_WAIT
        ↓ bounded due selection
transaction: row lock → claim → PUBLISHING → STARTED DeliveryAttempt
        ↓ commit
CP-001 package rebuild → CP-004 capability validation → adapter call
        ↓
transaction: token-guarded success, retry, or terminal finalization
```

It contains no live social adapter, OAuth, credentials, HTTP transport, Celery
task, daemon, or default production registry. `RecordingPlatformAdapter` remains
an explicitly injected test/development fake only.

## Due selection and bounded batches

`find_due_publications(now=..., limit=...)` selects only:

- `SCHEDULED` rows whose original `scheduled_for` is at or before `now`; and
- `RETRY_WAIT` rows whose separate `next_attempt_at` is at or before `now`.

Rows are ordered by that effective due time and then `PublicationJob.id`.
The default limit is 20 and the hard maximum is 100. No terminal, draft,
review, approved-but-unscheduled, future-scheduled, or active publishing row is
due. Retry timing never overwrites the human-approved `scheduled_for` value.

## Claim transaction and lease

`claim_due_publication(job_id, now=...)` uses `select_for_update()`, rechecks that
the row is due, creates an opaque UUID claim token, changes the job to
`PUBLISHING`, records claim and lease timestamps, increments the existing
`attempt_count`, and creates the corresponding `STARTED` `DeliveryAttempt`. All
of this commits atomically before an adapter can run. The V1 lease is 15 minutes.

The claim token identifies local worker ownership. It never replaces or reaches
an adapter as the remote idempotency key. Every finalizer checks the exact current
job status, token, attempt row, attempt number, destination, and publication key.
A stale or incorrect token raises a controlled ownership error and changes no
state.

The adapter call intentionally runs outside the row-lock transaction. No lock is
held across future HTTP work.

## DeliveryAttempt persistence

`DeliveryAttempt` is protected from parent deletion and exposed as
`PublicationJob.delivery_attempts`, ordered by `attempt_number`. Attempt numbers
start at one and are unique per job. Each row retains the job's exact CP-001
`publication_key` as `idempotency_key`, plus destination, start/finish timestamps,
narrow result fields, typed error classification, bounded safe error text,
retryability, and any next retry timestamp.

The lifecycle is deliberately narrow:

```text
STARTED → SUCCEEDED
STARTED → RETRYABLE_FAILURE
STARTED → PERMANENT_FAILURE
STARTED → UNCERTAIN
```

Important attempt identity fields cannot be changed, and terminal attempt data is
immutable through normal model saves. No OAuth token, traceback, giant provider
response, or generic response JSON is stored.

## Adapter invocation and package pinning

After the claim commits, `prepare_claimed_publication_delivery(...)` rebuilds the
authoritative CP-001 `PublicationPackage`, which revalidates the exact artifact
fingerprint. It then performs CP-004 registry lookup and capability validation.
The worker invokes the returned destination adapter without platform-specific
branching. It accepts only a consistent successful `AdapterDeliveryResult` with a
matching destination, non-retryable success, bounded result values, and at least
one stable external identity. A changed artifact or inconsistent result fails
closed and is not published locally.

## Success and typed failures

Successful finalization marks the attempt `SUCCEEDED` and the job `PUBLISHED`,
stores `published_at`, the existing external ID and URL fields, and clears claim,
lease, retry, and error state.

`AdapterTransientError` is the only automatic-retry signal. Other adapter errors
are terminal:

- `AdapterConfigurationError` → `configuration`;
- `AdapterCapabilityError` → `capability`;
- `AdapterPermanentError` → `permanent`; and
- an unexpected Python exception → `internal_failure`.

Arbitrary exceptions are never guessed to be transient. Stored messages contain
no traceback, are whitespace-normalized, redact common credential-shaped values,
and are limited to 2,000 characters. An empty worker registry is rejected before
due discovery or claiming, preventing fake `PUBLISHED` states when no live
composition root exists.

## Deterministic retry and exhaustion

The immutable V1 policy permits five total attempts and adds no jitter:

| Failed attempt | Next attempt |
| --- | --- |
| 1 | +5 minutes |
| 2 | +15 minutes |
| 3 | +45 minutes |
| 4 | +2 hours |
| 5 | none |

Known transient failures before attempt five produce `RETRYABLE_FAILURE` and move
only that job to `RETRY_WAIT`. The next attempt row is not created until the retry
is actually due and claimed. A transient failure on attempt five becomes
`PERMANENT_FAILURE`, changes the job to `FAILED`, and records
`retry_exhausted`; attempt six is never scheduled.

## Stale claims and uncertain delivery

`recover_stale_publication_claims(now=..., limit=...)` handles an expired
`PUBLISHING` lease conservatively. The active `STARTED` attempt becomes
`UNCERTAIN`, the job becomes `FAILED` with `uncertain_delivery`, and active claim
fields are cleared. It never invokes an adapter or automatically retries.

This distinction is essential:

- a transient error means the adapter reported a known non-success and retry is
  permitted;
- an expired claim means a worker could have published remotely and died before
  committing locally, so the remote outcome is unknown and replay could duplicate
  a post.

Future live adapters may add destination-specific reconciliation or idempotent
replay based on current official API support. CP-005 does not guess that behavior.

## Cross-platform isolation and delivery guarantee

Review approval remains atomic for one editorial group. External delivery does
not: Instagram, Facebook, TikTok, and YouTube `PublicationJob` rows are independent
units. One destination may retry or fail while already successful destinations
remain `PUBLISHED`; there is no compensating cross-platform rollback.

There is no distributed transaction spanning PostgreSQL and a social network, and
CP-005 does not claim exactly-once delivery. Safety comes from durable attempts,
claim ownership, a stable logical idempotency identity, and conservative uncertain
delivery handling. This is a duplicate-resistant foundation, not an exactly-once
guarantee.

## Service entry points

- `find_due_publications(...)` — bounded read-only due snapshot;
- `claim_due_publication(...)` — atomic single-job claim;
- `process_publication_job(job_id, registry, ...)` — safe single-job execution;
- `process_due_publications(registry, ...)` — bounded, failure-isolated batch;
- `recover_stale_publication_claims(...)` — no-retry uncertain recovery.

The immutable `WorkerBatchResult` reports examined, claimed, published,
retry-scheduled, failed, and skipped counts plus attempt IDs. No management command
is provided yet because the repository has no explicitly configured live adapter
composition root. A command backed by an empty or recording registry could create
misleading production behavior. A future live integration should construct the
registry explicitly and then call these services.

## PostgreSQL and SQLite

Production PostgreSQL uses transactional row locks. When the backend advertises
support, the worker requests `select_for_update(skip_locked=True)` so competing
workers can move past locked rows. The test settings use in-memory SQLite, where
row-level `select_for_update` and `skip_locked` semantics do not exist. SQLite tests
therefore validate due rules, atomic application transitions, token checks, and
attempt invariants only; they do not prove real multi-process locking behavior.

## Future live integration

Live platform work must proceed one destination at a time through CP-004, using
current official API documentation, explicit account/app/OAuth setup, secure
secret configuration, and retained recording-adapter regression coverage. CP-005
chooses no credentials, scopes, permissions, or first destination.
