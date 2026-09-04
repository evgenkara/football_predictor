# Magicscore Platform Adapter Foundation

## Scope and boundary

CP-004 defines the provider-neutral boundary between an eligible CP-001 publication
package and a destination-owned delivery implementation:

```text
SCHEDULED PublicationJob
        ↓
build_publication_package(...)
        ↓
immutable PublicationPackage
        ↓
PlatformAdapterRegistry
        ↓
PlatformAdapter
        ↓
future HTTP/OAuth transport
        ↓
immutable AdapterDeliveryResult
```

CP-004 owns package preparation, adapter lookup, capability checks, and invocation.
It does not own scheduling, polling, job claiming, retries, backoff, cron, Celery,
worker leases, attempt persistence, or `PublicationJob` state orchestration. CP-005
supplies those concerns downstream without changing the adapter protocol.

**CP-004 DOES NOT IMPLEMENT LIVE FACEBOOK, INSTAGRAM, TIKTOK, OR YOUTUBE API
DELIVERY.** It performs no OAuth or network request and contains no credentials or
platform request JSON.

## PublicationPackage authority

`content_engine.services.publications.PublicationPackage` remains the sole package
contract. CP-004 neither copies its publication identity into another DTO nor
selects, discovers, reads, sorts, or rerenders media. An adapter receives the exact
immutable object returned by `build_publication_package(...)`, preserving:

- `PublicationJob` and `ContentItem` identity;
- destination, placement, and media kind;
- exact approved caption;
- exact scheduled time;
- CP-001 `publication_key` as `idempotency_key`;
- exact pinned video or image path; and
- exact persisted carousel slide order plus manifest path.

Carousel filenames are never used for ordering. CP-001's persisted numeric slide
order is authoritative. Filesystem modification timestamps and file discovery play
no role in delivery preparation.

CP-001 permits packages for approved, scheduled, and publishing states because it
serves more than one lifecycle concern. The narrower CP-004
`prepare_publication_delivery(job, registry)` service requires the persisted job to
be exactly `SCHEDULED`. It does not transition it to `PUBLISHING`; CP-005 will own
that claim and state transition.

After a CP-005 claim commits, the sibling
`prepare_claimed_publication_delivery(job, registry)` path requires exactly
`PUBLISHING` and rebuilds the package immediately before worker invocation. This
retains CP-001 artifact pinning and CP-004 capability validation without holding a
database row lock across transport.

## Adapter contract

`PlatformAdapter` explicitly owns one `PublicationJob.Destination` and exposes:

```python
destination: str

def capabilities() -> AdapterCapabilities: ...
def publish(package: PublicationPackage) -> AdapterDeliveryResult: ...
```

An adapter treats the package as immutable input and returns an immutable value. It
does not need to mutate or save a Django model. `deliver_with_adapter(job, registry)`
is a platform-neutral convenience service: it prepares the scheduled package,
looks up the adapter, validates capabilities, invokes it, and returns the result to
its caller. It performs no publication lifecycle transition and persists no
delivery receipt.

## Registry and configuration

`PlatformAdapterRegistry` is an explicit instance with `register`, `get`, and
`contains` operations. It permits one adapter per governed destination, rejects
duplicates, and raises `AdapterConfigurationError` for missing destinations. There
is no mutable module-global registry, so tests and worker configurations remain
isolated.

The governed destination universe comes directly from `PublicationJob.Destination`:
Facebook, Instagram, TikTok, and YouTube. CP-004 adds no other destinations.

There is deliberately no production default adapter. An empty registry fails
closed. Future live adapters must receive settings and secrets explicitly through
their constructor or a composition-root settings integration. Credentials must
never be embedded in adapter code or package values.

## Capabilities

`AdapterCapabilities` is immutable and declares one governed destination plus
subsets of existing `PublicationJob.Placement` and `PublicationJob.MediaKind`
values. It creates no parallel string universe. Destination, placement, and media
kind are checked before transport; mismatch raises `AdapterCapabilityError`.

CP-001 destination/placement/media compatibility remains authoritative and cannot
be weakened by an adapter capability declaration. Current logical combinations
available to configured adapters are:

| Destination | Placement | Media kind |
| --- | --- | --- |
| Instagram | feed | single image |
| Instagram | carousel | carousel |
| Instagram | reel | video |
| Facebook | feed | single image |
| Facebook | reel | video |
| TikTok | video | video |
| YouTube | short | video |

This table describes internal contract compatibility, not live API support.

## Delivery result

`AdapterDeliveryResult` is immutable and contains destination, success,
external-publication ID, external URL, provider status, retryability, and a narrow
immutable string metadata mapping. CP-004 returns this value only to the caller; it
does not copy it into `PublicationJob.external_post_id`, `external_url`, or status
fields. CP-005 governs result persistence and lifecycle transitions; a successful
worker result must match the claimed destination and provide a stable external ID
or URL.

## Error taxonomy

All adapter-specific failures derive from `AdapterError` and expose explicit
`classification` and `retryable` attributes, so CP-005 will not need to parse error
messages:

| Error | Meaning | Retryable |
| --- | --- | --- |
| `AdapterConfigurationError` | adapter/configuration/credentials unavailable | no |
| `AdapterCapabilityError` | destination, placement, or media unsupported | no |
| `AdapterTransientError` | future timeout, temporary 5xx, or rate limit | yes |
| `AdapterPermanentError` | future invalid media/caption or permission rejection | no |

No real HTTP status or platform response mapping is implemented. Each future live
adapter must map the then-current official response contract into this taxonomy.

## Recording adapter

`RecordingPlatformAdapter` is an explicitly constructed offline fake for tests and
CP-005 regression coverage. It declares one destination and configurable governed
capabilities, records each exact `PublicationPackage` object in memory, and returns
a deterministic successful result. Its synthetic external ID is derived from the
CP-001 idempotency key with SHA-256; it contains no randomness. Repeating an
explicit invocation records another attempt but retains the same logical
idempotency identity and synthetic external ID. Result metadata exposes the exact
received idempotency key.

The recording adapter is never auto-registered and is not a production success
fallback. It makes zero network calls.

## State and transport safety

Neither preparation nor adapter invocation changes `PublicationJob.status`,
`approved_at`, `scheduled_for`, `published_at`, attempt counters, external IDs, URLs,
or error fields. In particular, an invocation leaves the job `SCHEDULED`. CP-004
adds no delivery-attempt, retry-schedule, lease, outbox, or task-queue model and
requires no migration.

CP-005 adds durable attempts, claim/lease ownership, retry, and finalization around
this unchanged CP-004 boundary. Direct calls to CP-004 preparation/invocation still
do not mutate job state. See
[Publication Delivery Worker](CONTENT_DELIVERY_WORKER.md).

Future live adapters require separate work based on current official API
documentation, platform app/account setup, OAuth credentials, platform permissions
or review where applicable, and secure secret configuration. Meta Graph, TikTok
Content Posting, and YouTube upload request contracts are intentionally not guessed
here.

## Future milestones

- Live platform integrations enabled one platform at a time through CP-004
- VS-001 — Unified Visual System (separate)
