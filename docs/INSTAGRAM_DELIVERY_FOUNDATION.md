# LIVE-001A: Instagram delivery foundation

**LIVE-001A is not a live publisher.** It adds no registered Instagram adapter,
HTTP implementation, hosting provider, OAuth flow, token database, scheduler,
model change or migration. Existing CP-004 recording adapters and CP-005 worker
claims, retry policy and idempotency remain unchanged.

```text
PublicationPackage
      ↓
InstagramAdapter (future LIVE-001B)
      ↓
MediaStaging
      ↓
transport derivative if required
      ↓
public temporary HTTPS URL
      ↓
InstagramClient
```

The staging preparation phase creates a derivative before calling `stage()`.
The client receives the resulting temporary URL. Instagram fetches media itself;
a local path cannot serve as its publishing transport.

## Configuration and secrets

The project uses `os.environ` and loads dotenv during normal Django settings
initialization. `InstagramConfig.from_environment()` follows that style but reads
only when explicitly called by a client composition root. It never loads dotenv
itself. Importing modules/settings requires no Instagram credentials.

Environment variable names (intentionally no example values):

- `INSTAGRAM_ACCESS_TOKEN` — required on client creation.
- `INSTAGRAM_USER_ID` — required numeric account ID.
- `INSTAGRAM_API_VERSION` — required explicit version; no implicit latest version.
- `INSTAGRAM_APP_SECRET` — optional, reserved for future transport needs.

The user-confirmed integration is Instagram Login API on `graph.instagram.com`,
with a Professional BUSINESS account and `instagram_business_basic` plus
`instagram_business_content_publish`. This milestone makes no calls to verify
permissions or credentials. Version validation checks syntax only, not support.

Config repr is always redacted; token values and request arguments are excluded
from repr. Errors retain no provider message, body, URL, headers, or credentials.
Unexpected transport exceptions are replaced outside the exception handler so
their original exception context cannot leak into CP-005 error persistence.
Future transports must use the same rules and must never log request/config/token
objects or serialize their private fields into diagnostic records. Signed staging
URLs are hidden from staging/request repr and are never canonical asset URLs.

`create_live_instagram_client()` fails closed even with valid config because
LIVE-001A has no live transport. Tests explicitly inject synthetic values; normal
worker registry construction does not register any Instagram implementation.

## Client and failure contracts

`InstagramTransport.execute()` accepts a typed operation and private arguments;
it returns typed results or `InstagramFailure`. `InstagramClient` exposes profile,
image container, video/Reel container, image/video carousel children, ordered
carousel parent, container status, publish, and long-lived token refresh methods.
No HTTP endpoints or payload serializer are implemented. `RecordingInstagramTransport`
returns deterministic offline IDs and records only operation names. Those IDs do
not establish remote publish idempotency or simulate remote container lifecycle.

Container statuses parse strictly as `IN_PROGRESS`, `FINISHED`, `ERROR`, `EXPIRED`,
and `PUBLISHED`. Unknown statuses fail closed. Future LIVE-001B owns polling,
readiness gates, expired-container handling, and reconciliation before republishing;
`IN_PROGRESS` must not be treated as published and `PUBLISHED` requires reconciliation.
This client foundation does not poll or enforce a publishing state machine.

Failures retain bounded integer HTTP status, Graph `code` and `error_subcode`,
network-failure and transient flags, and allowlisted Graph `type` values
(`OAuthException`, `GraphMethodException`; unknown types are discarded). Mapping:

| Signal | Existing CP-004/005 classification |
| --- | --- |
| Missing/invalid config, HTTP 401 | configuration |
| Unsupported local media/container contract | capability |
| Network failure, HTTP 408/429/5xx, explicit Graph transient flag | transient/retryable |
| Other rejection, malformed result, unknown container status | permanent |

Graph code/subcode-specific semantics deliberately await verification in LIVE-001B;
this is conservative foundation mapping, not a complete Meta error catalog.
Refresh errors carry `operation=token_refresh`, including eligibility failures;
publishing-side errors carry `operation=publishing`. Transient errors subclass
`AdapterTransientError`, as required by CP-005's retry decision.

`LongLivedToken` exists only in memory. `TokenRefreshPolicy` requires explicit
minimum age and refresh-before duration. Eligibility excludes tokens before the
minimum age and at/after known expiry; `due()` selects eligible tokens approaching
expiry. Unknown expiry allows explicit eligible refresh but has no inferred due
date. All timestamps are aware. Future transport must refresh the token explicitly
passed to `refresh_long_lived_token`, and return new lifecycle metadata. No token
is persisted and no background job is scheduled.

## Exact pins, derivatives and staging leases

CP-001 remains authoritative. `PublicationPackage` contains paths, not hashes.
The application-layer `resolve_pinned_media(package)` reloads its job, compares
the rebuilt CP-001 package, then uses `validate_pinned_publication_artifact()` to
resolve the exact fingerprint, path and per-file SHA-256. It never chooses a newer
render. Carousel pins use the existing persisted slide order. The client and
staging modules have no collector, football-domain or inference integration.

`PinnedMedia.identity` hashes the CP-001 fingerprint, exact path, source content
hash and media type. `TransportMedia` retains that pin and hashes its own bytes.
Unconverted media must match the pinned hash. The caller supplies local immutable
bytes; this milestone adds no filesystem discovery or artifact reader.

`create_jpeg_derivative()` verifies the master PNG hash, decodes it with the existing
Pillow dependency, and writes JPEG into a new in-memory buffer. It never writes a
file or changes the master. The frozen `JpegConversionSpec` governs quality 90,
subsampling 0, no optimization/progressive encoding, RGB, white alpha background,
stripped metadata and no resizing. Animated PNGs are rejected. The transport
identity includes source identity, derivative SHA-256, media type, policy metadata
and Pillow/libjpeg versions. Determinism is scoped to those encoder versions;
cross-version equality is not promised. Platform size/aspect constraints belong
to the future adapter. No graphics render model or master artifact changes.

`MediaStaging` exposes `stage`, idempotent `revoke`, and expiry `cleanup`. A staged
lease has explicit aware creation/expiry times and a positive TTL. Transport
identity is independent of time; lease identity also hashes its validity window.
Thus retrying the same lease is deterministic while a later lease is distinct.
Revocation cannot reopen the same lease or invalidate a subsequent lease.

`InMemoryMediaStaging` stores only temporary bytes, enforces expiry on reads,
deletes revoked/expired objects and preserves input order through
`stage_ordered_media`. Its `https://media-staging.invalid/` URLs are deliberately
unreachable fake URLs. HTTPS validation rejects credentials, fragments, malformed
ports and obvious local/private addresses without DNS or network activity. A real
staging provider must guarantee public reachability and lifetime long enough for
Instagram to fetch/process media; syntax validation alone cannot prove reachability.
Cleanup and revocation delete staging copies only, never CP-001 artifacts.

## Validation

Focused coverage: `tests.safe.test_instagram_foundation`.
Full safe suite: `tests.safe tests.api tests.web --settings=config.settings_test`.
Use isolated environment variables, disable dotenv loading and block network
connections while running these tests. Only in-memory SQLite is required.
