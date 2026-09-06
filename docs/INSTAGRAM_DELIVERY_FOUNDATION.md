# Instagram delivery: LIVE-001A foundation and LIVE-001B integration

**LIVE-001A is not a live publisher. LIVE-001B contains production-capable code,
and LIVE-001C2 provides an explicit, default-OFF runtime composition root.
The operator has confirmed the first end-to-end live success (see LIVE-001C4 below).** There is no hosting provider, OAuth UI, token
database, scheduler, model change or migration. CP-005 retains retry authority.

```text
PublicationPackage
      ↓
InstagramPlatformAdapter
      ↓
exact pinned media
      ↓
transport derivative if required
      ↓
MediaStaging → public temporary HTTPS URL
      ↓
InstagramClient
      ↓
Graph API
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

`create_live_instagram_client(config, timeout_seconds=...)` explicitly constructs
an HTTP transport without opening a connection. Its timeout is required; there
is no default registry registration. Calling client methods can perform HTTP, so
tests inject offline connections and synthetic credentials instead.

## Client and failure contracts

`InstagramTransport.execute()` accepts a typed operation and private arguments;
it returns typed results or `InstagramFailure`. `InstagramClient` exposes profile,
image container, video/Reel container, image/video carousel children, ordered
carousel parent, container status, publish, and long-lived token refresh methods.
`RecordingInstagramTransport` remains an offline fake; its IDs do not establish
remote publish idempotency or simulate remote container lifecycle.

`InstagramHTTPTransport` uses Python's `http.client.HTTPSConnection`, verified TLS,
a fixed `graph.instagram.com` host and explicit socket timeout. Each execution
creates/closes one connection and sends at most one request. There are no redirects,
automatic retries, proxy-environment lookup, HTTP logging or wire debug output.
Responses are limited to 1 MiB and validated as JSON objects with operation-specific
fields; unknown IDs/statuses and malformed results fail closed. No response body is
attached to exceptions. A connection-close error cannot discard a confirmed post ID.

| Operation | Serialization |
| --- | --- |
| Profile | `GET /{version}/me?fields=user_id,username` |
| Image | `POST /{version}/{user_id}/media`, form `image_url`, `caption` |
| Reel/video child | Same POST, `video_url`, `media_type=REELS` or child `VIDEO` |
| Carousel child | Image/video form with `is_carousel_item=true`; no child caption |
| Carousel parent | Same POST, `media_type=CAROUSEL`, ordered comma-separated `children`, `caption` |
| Status | `GET /{version}/{container_id}?fields=status_code` |
| Publish | `POST /{version}/{user_id}/media_publish`, form `creation_id` |
| Refresh | `GET /refresh_access_token`, `grant_type=ig_refresh_token`, explicit input token |

Graph data routes always use `INSTAGRAM_API_VERSION`. The token lifecycle refresh
endpoint uses its documented fixed unversioned route, not an implicit/latest Graph
version. Normal operations use only Bearer Authorization for tokens; signed media
URLs stay in POST form bodies. Refresh is the sole query-token exception, following
its documented `access_token` parameter; no speculative header-only fallback or
retry is performed. This path must never be logged. App Secret is not transmitted.

Container statuses parse strictly as `IN_PROGRESS`, `FINISHED`, `ERROR`, `EXPIRED`,
and `PUBLISHED`. `wait_until_ready()` accepts an explicit `PollingPolicy` and injected
monotonic clock/sleeper. `IN_PROGRESS` polls within attempt/time limits; `FINISHED`
permits publishing. `ERROR`/`EXPIRED` are permanent; `PUBLISHED` raises an uncertain
reconciliation error and never triggers publish. Unknown states fail closed.
Polling exhaustion is transient, but does not revoke media still being ingested.

Failures retain bounded integer HTTP status, Graph `code` and `error_subcode`,
network-failure and transient flags, and allowlisted Graph `type` values
(`OAuthException`, `GraphMethodException`; unknown types are discarded). Mapping:

| Signal | Existing CP-004/005 classification |
| --- | --- |
| Missing/invalid config, HTTP 401/403, Graph codes 10/190/200 | configuration |
| Unsupported local media/container contract | capability |
| Network failure, HTTP 408/429/5xx, explicit Graph transient flag | transient/retryable |
| Other rejection, malformed result, unknown container status | permanent |
| Ambiguous publish result or already-PUBLISHED container | uncertain_delivery, no retry |

This is a conservative mapping, not a complete Meta error catalog. Unknown numeric
codes/subcodes remain diagnostics; provider messages are never parsed for decisions.
For conflicting signals, ambiguity takes precedence, then HTTP auth, then network/
transient HTTP flags, then the small Graph auth/permission allowlist.
Refresh errors carry `operation=token_refresh`, including eligibility failures;
publishing-side errors carry `operation=publishing`. Transient errors subclass
`AdapterTransientError`, as required by CP-005's retry decision.

`LongLivedToken` exists only in memory. `TokenRefreshPolicy` requires explicit
minimum age and refresh-before duration. Eligibility excludes tokens before the
minimum age and at/after known expiry; `due()` selects eligible tokens approaching
expiry. Unknown expiry allows explicit eligible refresh but has no inferred due
date. All timestamps are aware. Future transport must refresh the token explicitly
passed to `refresh_long_lived_token`; HTTP transport returns new issuance/expiry
metadata from the validated response. No token
is persisted and no background job is scheduled.

## Adapter execution and duplicate safety

`InstagramPlatformAdapter` takes client, staging, exact-pin resolver, byte reader,
wall/monotonic clocks, sleeper, TTL and polling policy through injection. No dependency
is created inside `publish()`. The resolver should be `resolve_pinned_media`; the
optional `LocalArtifactReader(root)` reads under an explicit root, rejects paths
resolving outside it and verifies the source hash. Every master is verified before
the first stage/create call. Unsupported media combinations fail before transport.

Single images use a JPEG derivative when the pinned master is PNG; videos stage the
exact MP4 bytes. Both create a container, wait for FINISHED, and publish once.
Carousels preserve CP-001 order: stage/create each child, wait for readiness, create
the ordered parent, wait for readiness, and publish only that parent. No filename
sorting or newest-render selection occurs. Success returns the validated remote
media ID, no invented permalink, and only allowlisted staging-cleanup metadata.

The complete adapter budget defaults to 600 seconds and must be shorter than
CP-005's 15-minute lease. Every new remote operation, especially publish, is gated
by that deadline; polling shares the same deadline across all children. Staging TTL
must exceed the complete delivery budget. Injected dependencies must be bounded;
socket timeout bounds blocking IO inactivity, not arbitrary execution time in an
injected reader/stager. A worker crash/lease overrun still uses CP-005 stale-claim
recovery, never an automatic second publish.

`AdapterUncertainError` is an additive, nonretryable CP-004 error. CP-005 maps it to
existing `DeliveryAttempt.UNCERTAIN` and `PublicationJob.FAILED`, clears retry time
and retains the claim-ownership checks. No schema changes are needed. Safe numeric
container IDs are included in error diagnostics for later reconciliation.

After publish submission, network/write/read failures, 408/5xx, redirects, malformed
JSON and success responses without a valid media ID are uncertain. Only an explicit
structured 4xx Graph rejection (excluding 408) is treated as a known rejection;
429 may then follow CP-005 retry policy. The client also treats unknown exceptions
or malformed typed results during publish as uncertain. There is no transport or
adapter retry of `media_publish`. CP-005 will not reclaim a FAILED job. Operators
must reconcile before any separately authorized new publication intent; no remote
exactly-once guarantee is claimed.

Staging is revoked after confirmed publication or controlled permanent failure.
Pending/transient processing and ambiguous publication retain staged bytes until
their configured expiry; select sufficient TTL for the reconciliation window.
Cleanup failures after success return `staging_cleanup=deferred` and cannot cause
another publish. Recovery/expiry cleanup execution is a future hosting concern.

## Exact pins, derivatives and staging leases

CP-001 remains authoritative. `PublicationPackage` contains paths, not hashes.
The application-layer `resolve_pinned_media(package)` reloads its job, compares
the rebuilt CP-001 package, then uses `validate_pinned_publication_artifact()` to
resolve the exact fingerprint, path and per-file SHA-256. It never chooses a newer
render. Carousel pins use the existing persisted slide order. The client and
staging modules have no collector, football-domain or inference integration.

`PinnedMedia.identity` hashes the CP-001 fingerprint, exact path, source content
hash and media type. `TransportMedia` retains that pin and hashes its own bytes.
Unconverted media must match the pinned hash. The injected reader supplies immutable
bytes from the selected path; there is no filesystem discovery.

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

Focused coverage: `tests.safe.test_instagram_foundation`, `tests.safe.test_instagram_live`,
and `tests.safe.test_publication_worker`.
Full safe suite: `tests.safe tests.api tests.web --settings=config.settings_test`.
Use isolated environment variables, disable dotenv loading and block network
connections while running these tests. Only in-memory SQLite is required.

## API references and remaining runtime verification

Serialization follows the [Meta-owned Instagram collection](https://www.postman.com/meta/instagram/documentation/6yqw8pt/instagram-api?entity=request-23987686-ab559ffb-8e2c-4b0a-b43a-5737b6d2f672)
for publishing parameters, Bearer authorization and ordered carousel children.
The narrow auth/permission mapping is corroborated by the
[Facebook SDK error mapper](https://github.com/facebookarchive/php-graph-sdk/blob/5.x/src/Facebook/Exceptions/FacebookResponseException.php).
The [refresh reference](https://developers.facebook.com/docs/instagram-platform/reference/refresh_access_token/)
documents the token lifecycle route; the developer-site fetch was rate-limited
during this task. No live compatibility test was attempted. Before runtime activation,
verify the chosen API version, permissions, refresh behavior, production media
constraints, staging reachability and retention in a separately authorized smoke test.

## LIVE-001C1: private Cloudflare R2 media staging

```text
TransportMedia
      ↓
R2MediaStaging
      ↓
private R2 object
      ↓
short-lived presigned HTTPS GET
      ↓
Instagram fetch
```

`content_engine.delivery.r2_staging.R2MediaStaging` implements the existing
`MediaStaging` contract. LIVE-001C2 wires it into the opt-in runtime below. Construct it
explicitly with `R2Config` (or lazy `os.environ` configuration), optionally injecting
an S3 client and UTC clock for offline testing. Imports do not create clients or
load dotenv. Configuration is validated only when live staging is constructed.
Required settings have no usable defaults:

- `R2_ACCESS_KEY_ID`
- `R2_SECRET_ACCESS_KEY`
- `R2_ENDPOINT` — explicit HTTPS S3 endpoint origin, without a path or query.
- `R2_BUCKET_NAME` — production operator value: `magicscore-media-staging`.

The bucket must remain private; this code neither changes its policy nor sends
public ACLs. It uploads exact `TransportMedia.content` with its exact `ContentType`
and `CacheControl: no-store`, without reading or deleting master artifacts.
Keys are `staging/v1/{transport_identity}/{lease_identity}`. Transport identity binds
source provenance, exact byte hash, type and conversion policy. Lease identity hashes
transport identity plus UTC start/expiry, matching the foundation convention.
Filenames are never interpolated into keys. Repeated identical leases use the same
key and may repeat an idempotent PUT. Later leases use separate keys, preserving
transport identity while preventing an older revoke from deleting a newer lease.

TTL must be 1–3600 whole seconds. GET signing uses the remaining lease seconds after
PUT (rounded down), never a fresh full TTL on retry. Expired/future leases fail
closed; production clocks must be synchronized. URLs pass HTTPS validation and are
hidden from `StagedMedia` repr. They must not enter CP-005 diagnostics. Config repr
is redacted; mapped exceptions contain only static messages, with no retained SDK
exception context, provider response, credentials or URL. Do not enable SDK HTTP
wire/debug logging in a deployment handling credentials or signed URLs.

The boto3 client uses explicit credentials/endpoint, region `auto`, signature
`s3v4`, path addressing, connect timeout 5s, read timeout 30s, and standard retry
mode with `total_max_attempts=1` (no SDK retries). Checksums are requested only when
required by the operation. Application delivery retry policy remains unchanged.
Network/timeouts, throttling and 5xx map to transient failures; credential/access
and bucket configuration failures map to configuration errors; deterministic
object rejection and malformed local contracts map to permanent errors.

`revoke(identity)` deletes only the exact known lease key and is idempotent,
including `NoSuchKey` responses. Unknown valid identities cause no S3 request.
`cleanup(now=...)` deletes only expired leases recorded by this instance, including
potential objects from failed PUT/signing attempts. Failed deletes retain metadata
for retry. No bucket listing or bulk deletion exists. Revoked leases cannot reopen
within that instance; later leases remain valid.

**Limitation:** bookkeeping and revocation tombstones are process-local. Keep the
instance alive for its leases. Restarted/other processes cannot discover or revoke
these objects; bytes may remain after URL expiry. Durable cleanup and revocation
coordination need a separately authorized persistent lease index or operator-owned
retention policy. No DB model, migration, cleanup worker or scheduler is added here.
Concurrent calls on one instance are serialized; cross-instance ownership is not
provided. This limitation must be addressed before production activation.

The operator reported a successful manual R2 smoke test outside Codex: PUT,
presigned GET, byte match, DELETE and deletion verification. Codex did not call
live R2, Cloudflare or Instagram. LIVE-001C1 validation uses fake S3 clients and
socket/DNS guards; it does not load the user's `.env` or use real credentials.
Focused tests: `tests.safe.test_r2_staging`; relevant existing contract tests:
`tests.safe.test_instagram_foundation.MediaStagingTests` (staging only).


## LIVE-001C2: explicit CP-005 runtime composition

`content_engine.delivery.runtime.build_publication_delivery_registry(environ=None)`
returns a new `PlatformAdapterRegistry`. Call it once per worker process and pass
that registry to the existing CP-005 worker functions. Construction never starts
jobs, reads artifact bytes, sends HTTP requests, uploads objects or signs URLs.
LIVE-001C3 adds the explicit one-shot command below; there is no automatic worker activation.

`INSTAGRAM_DELIVERY_ENABLED` defaults OFF. Missing, empty, `false`, `0`, `no`,
`off` omit the Instagram adapter even when credentials exist. The registry is
empty when Facebook is also disabled. Only `true`, `1`,
`yes`, `on` enable construction (case-insensitive, surrounding whitespace ignored).
Other values raise `AdapterConfigurationError`. Enabled delivery requires all
Instagram and R2 configuration listed above; missing or invalid configuration
fails with a sanitized `AdapterConfigurationError`. Secrets and IDs have no
usable defaults. API version remains explicitly required.

The root validates configuration, calls `create_live_instagram_client` to build
`InstagramHTTPTransport` / `InstagramClient`, constructs `R2MediaStaging` and
`LocalArtifactReader`, and registers `InstagramPlatformAdapter`, using
`resolve_pinned_media`, UTC time, monotonic time and sleep. The SDK client is
created only during this explicit call. Imports do not construct live dependencies.
Existing manually assembled recording registries and CP-005 worker logic are unchanged.

The governed artifact root is the existing absolute `settings.BASE_DIR`, matching
renderers and CP-001 paths such as `artifacts/content/graphics/...`; cwd is never
used. `CONTENT_ASSET_ROOT` governs input assets, not these rendered outputs.
`PinnedMedia` rejects absolute/traversal paths; `LocalArtifactReader` resolves
paths and rejects escapes (including symlinks) outside its configured root.

Optional operational environment values:

| Variable | Default | Constraint |
| --- | --- | --- |
| `INSTAGRAM_HTTP_TIMEOUT_SECONDS` | 30 | Positive, no greater than delivery budget |
| `INSTAGRAM_DELIVERY_TIMEOUT_SECONDS` | 600 | Positive, less than CP-005 lease |
| `INSTAGRAM_STAGING_TTL_SECONDS` | 1800 | Whole seconds, greater than delivery budget, at most 3600 |
| `INSTAGRAM_POLLING_INTERVAL_SECONDS` | 1 | Finite and positive |
| `INSTAGRAM_POLLING_MAX_ATTEMPTS` | 5 | Integer, 1–100 |
| `INSTAGRAM_POLLING_TIMEOUT_SECONDS` | 60 | Finite and positive; readiness also respects delivery deadline |

R2 retains its existing bounded SDK timeouts and single-attempt policy.
Focused composition tests: `tests.safe.test_delivery_runtime`. Validation uses
synthetic configuration, disabled dotenv, blocked sockets/DNS and in-memory SQLite.
The full suite is unnecessary because worker semantics are unchanged. No live
smoke test belongs to this milestone; LIVE-001C3 requires separate authorization.


## LIVE-001C4: operator runbook and safe diagnostics

The operator confirmed this real end-to-end path before C4; Codex did not repeat
it or query Meta/R2:

```text
private R2 → presigned GET → Instagram container → FINISHED
           → media_publish → PUBLISHED
```

First live success: `PublicationJob #2`, destination `instagram`, status
`published`, `external_post_id = 18069957611733868` (not a secret).
Job #1 correctly ended in permanent failure because `INSTAGRAM_USER_ID` was
incorrect. This smoke test confirms publishing, not token refresh or every format.

### One-shot operation

Keep credentials outside Git. Never provide `.env` to Codex, attach it to a
conversation, or commit it. Supply runtime secrets through the operator-managed
environment. Keep the R2 staging bucket private; only the temporary presigned GET
allows Instagram to fetch the staged copy. Never log signed URLs or SDK wire data.

Required environment names (no credential values):
`INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID`, `INSTAGRAM_API_VERSION`,
`R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT`, `R2_BUCKET_NAME`.
`INSTAGRAM_APP_SECRET` remains optional. Normal Django deployment settings are
also required; this command does not provision them.

`INSTAGRAM_DELIVERY_ENABLED` defaults OFF. The provider-neutral one-shot command
uses the runtime registry as the authority for enabled destinations (`true/1/yes/on`,
case-insensitive, whitespace ignored). Facebook has its independent default-OFF
`FACEBOOK_DELIVERY_ENABLED` flag; enabling one provider cannot authorize the other
destination. Set flags only in the authorized runtime.
After creating, reviewing, approving and scheduling a governed Instagram intent,
run once with its explicit due job ID:

```sh
python manage.py deliver_publication_job <job_id> --confirm-live-delivery
```

The command does not create an intent or bypass CP-005 claims, due times, retry
budgets or governance. It emits compact safe JSON; a failed delivery returns a
nonzero command exit with only the safe classification, not the detailed error.

### Diagnosis and retry decisions

Read `DeliveryAttempt.error_message` / `PublicationJob.last_error` for bounded
sanitized diagnostics. For example (CP-005 also prefixes the exception class and,
for `last_error`, classification):

```text
Instagram publishing failed (classification=permanent, http_status=400, code=100, subcode=33, is_transient=false, container_id=101).
```

Only the enum operation, fixed classification, bounded integer HTTP status/Graph
code/subcode, boolean transient flag and validated 1–64 ASCII-digit container ID
are rendered. Missing numeric fields/container ID are omitted. The flag retains
existing semantics: only literal boolean true is true; absent/invalid is false.
Graph messages, raw JSON, arbitrary Graph types, provider exception text/chains,
headers, URLs and secrets are excluded. Existing historical errors are not rewritten.

- **Permanent:** deterministic input/provider rejection; terminal, no retry.
- **Configuration:** HTTP 401/403 or Graph auth/permission codes 10/190/200;
  terminal. Existing precedence is unchanged: after HTTP 401/403, explicit
  transient/network/408/429/5xx signals take precedence over Graph codes.
- **Transient:** network, HTTP 408/429/5xx or explicit transient flag, unless
  publish is ambiguous; CP-005 retains bounded backoff and retry authority.
- **Uncertain delivery:** publication may already exist. Ambiguous publish takes
  precedence over other signals; the attempt is `UNCERTAIN`, the job `FAILED`,
  with no automatic retry. Reconcile the remote outcome before any new intent.

Never manually rerun/reset a FAILED job or an UNCERTAIN attempt. Correct the
underlying problem and create a new governed publication intent for a new attempt;
for uncertain outcomes first reconcile to avoid duplicate publication. Do not
reset Job #1 or rerun the already published Job #2.

### Cleanup after confirmed publication

Confirmed publish triggers revocation of the staged R2 object. A revoke failure
leaves the confirmed job `PUBLISHED`, preserves its external ID and cannot turn
success into a retry. The adapter reports `staging_cleanup=deferred` in its result
metadata; CP-005 does not persist that metadata or include it in CLI output.
R2 lifecycle expiry/deletion fallback is an operator-owned concern. Presigned URL
expiry does not delete bytes. Process-local staging bookkeeping cannot recover
leases after restart; C4 adds no durable lease DB/index or cleanup scheduler.
