# YouTube delivery foundation — YT-001A / YT-001B1 / YT-001B / YT-001C1 / YT-001C2

**Runtime composition and provider-neutral one-shot integration implemented. YouTube defaults OFF. Production migration and OAuth onboarding not performed. No live upload.**

## YT-001B: platform adapter implemented

```text
foundation                 ✓
governed metadata          ✓
two-phase upload client    ✓
platform adapter           ✓
OAuth refresh provider     ✓
runtime composition        ✓
one-shot integration       ✓
production migration       ✗
OAuth onboarding           ✗
live upload                ✗
```

YT-001B performs no live upload.

```text
PublicationJob
→ PublicationPackage
→ YouTubePlatformAdapter
→ exact MP4
→ start resumable session
→ deadline check
→ upload exact bytes
→ YouTube video ID
```

The explicitly constructed adapter supports only YOUTUBE / SHORT / VIDEO. It
resolves exactly one `PinnedMedia` with `resolve_pinned_media`, requires an exact
match with `package.artifact_paths` and MIME `video/mp4`, reads through the
provider-neutral `LocalArtifactReader`, and verifies the SHA again before upload.
Tests inject a resolver to avoid database access. No directory discovery,
transcoding, derivative, staging or R2 is involved; original bytes are unchanged.

Only the governed snapshot supplies `YouTubeRequest`: `package.title` → title,
`package.caption` → description, `package.visibility` → privacy_status. The typed
request validates these values; the adapter classifies invalid metadata as
configuration. There are no title or privacy fallbacks.

The injected client is called once with `start_upload(request)`, then once with
`finish_upload(prepared)`. The adapter never calls the convenience wrapper.
A finite positive delivery budget must be strictly below CP-005's worker lease.
The monotonic deadline is checked before artifact processing, before session
creation, after session creation and immediately before invoking byte upload.
Expiry after session creation is transient: finish is never called, no MP4 is
submitted, and the session is abandoned without cleanup or reconciliation.
These checks gate submission; they cannot interrupt a synchronous in-flight PUT.

Bounded typed YouTube diagnostics retain configuration/permanent/transient/
uncertain classifications. Unknown preparation failures become safe configuration
errors (OS/network failures are transient). Unknown failures during or after the
finish invocation are conservatively uncertain. Raw exception messages and chains
are discarded. No retry or second session is created within the adapter.

Success returns the exact validated video ID and `provider_status="uploaded"`,
without a watch URL or a claim of public visibility. Offline CP-005 finalizer tests
verify accepted success, retry before bytes, and terminal UNCERTAIN after bytes;
worker core and runtime registration are unchanged.

### Governed publication metadata

```text
ContentItem.title
→ snapshotted into PublicationJob.title_text at intent creation
→ immutable after approval
→ PublicationPackage.title
→ YouTube title

PublicationJob.visibility
→ PublicationPackage.visibility
→ YouTube privacyStatus

PublicationJob.caption_text
→ PublicationPackage.caption
→ YouTube description
```

`create_publication_job(..., title_text=None, visibility=None)` snapshots the
persisted content title for YouTube unless an explicit title override is supplied.
A YouTube SHORT/VIDEO job requires a valid typed-request title and explicitly
supplied `private`, `unlisted` or `public` visibility. No privacy fallback exists.
The title validation is shared with the typed request: nonblank, at most 100
characters/400 UTF-8 bytes, no angle brackets, CR/LF or prohibited controls.
Title text is preserved exactly, without trimming, splitting or truncation.

The planner's existing typed `PublicationTarget` accepts optional visibility and
forwards it to intent creation. Its default remains `None`: the current default
policy cannot create YouTube intents until visibility is explicitly selected.
The existing planner skips targets rejected by validation. Regression fixtures
supply explicit synthetic `private` targets, retaining all cross-post/review
assertions; no production privacy policy is selected by this change.

Instagram/Facebook calls without new arguments retain blank title and visibility;
non-YouTube visibility must stay blank, and a generic title is optional.
`update_publication_metadata(job, title_text=..., visibility=...)` locks and
validates the persisted row, permitting only DRAFT and READY_FOR_REVIEW. Title and
visibility join the existing identity lock after approval. Existing-intent reuse
checks title, visibility and caption; conflicts raise ValidationError without
mutating the original intent. Changing ContentItem later cannot change a package.

Migration `0013_publicationjob_governed_metadata` adds only two bounded fields.
Existing rows receive empty strings; there is no ContentItem backfill or identity
rewrite. The migration has only been exercised against isolated in-memory SQLite,
not applied to production.

### Two-phase client and CP-005 boundary

```python
prepared = client.start_upload(request)  # token + session only; no MP4 submission
# Adapter regains control and checks the CP-005 deadline here.
video = client.finish_upload(prepared)   # one exact MP4 PUT attempt
```

The client takes a private immutable request snapshot. The opaque process-local
`YouTubePreparedUpload` has no payload attributes and its repr is
`YouTubePreparedUpload(<redacted>)`. Token, session URL, exact bytes and metadata
remain in the owning client's private weak-key storage. The session fingerprint
must match the snapshot. Another client, forged/copied handles, request overrides
and handle reuse are rejected before transport upload. Consumption occurs under
a lock before the upload attempt, including failed attempts. No internal retry is
performed. `upload_video(request)` remains a start/finish convenience wrapper.

Abandoning the handle submits no MP4 and creates no publication uncertainty.
Dropping it releases the client's private payload; the server session may expire
naturally. No cleanup API, DB persistence or recovery/resume mechanism is added.
The adapter enforces the deadline at this API boundary.
Socket timeout alone is still not a total delivery deadline.

Token/session failures keep their existing configuration/permanent/transient
classification and never imply publication uncertainty. Once byte submission may
have occurred, ambiguous outcomes and unknown upload exceptions remain terminal
`uncertain_delivery`, with no blind retry. The existing narrower transport proof
of failure before byte submission retains its transient classification.

The client/transport foundation has no ORM imports or publication job logic. The
shared metadata validator is pure Python. The application-layer adapter reuses
the existing publication resolver and CP-005 lease constant. The adapter itself owns no runtime
registry entry, enable flag, staging or transcoding; C2 composes it externally.
Its capabilities are YOUTUBE / SHORT / VIDEO with exact pinned MP4 bytes.

## YT-001C2: runtime and one-shot command

`YOUTUBE_DELIVERY_ENABLED` defaults OFF. The registry independently parses
Instagram, Facebook and YouTube flags: `true` / `1` / `yes` / `on` opt in;
missing / empty / `false` / `0` / `no` / `off` opt out (case and outer whitespace
are normalized). Invalid flags fail closed with sanitized configuration errors.
All eight combinations are supported; all OFF produces an empty registry.

Required credential environment names (no values):

- `YOUTUBE_CLIENT_ID`
- `YOUTUBE_CLIENT_SECRET`
- `YOUTUBE_REFRESH_TOKEN`

Runtime tunables default to 30 seconds for `YOUTUBE_OAUTH_HTTP_TIMEOUT_SECONDS`,
120 seconds for `YOUTUBE_HTTP_TIMEOUT_SECONDS`, and 600 seconds for
`YOUTUBE_DELIVERY_TIMEOUT_SECONDS`. Each must be finite and positive.
`delivery_timeout + youtube_http_timeout < DELIVERY_LEASE_DURATION` is strict:
600 + 120 < 900, reserving 180 seconds before the 15-minute lease expires.
This also ensures delivery_timeout < lease. The adapter checks its monotonic
deadline after token/session preparation and immediately before the exact PUT.
The reservation is a configured HTTP budget, not a hard wall-clock cancellation:
existing transports use socket-operation timeouts, and slow multi-operation
requests can exceed one timeout. Worker lease semantics and transports are unchanged.

```text
YOUTUBE_DELIVERY_ENABLED=true
        ↓
runtime registry
        ↓
PublicationJob YOUTUBE
        ↓
CP-005 worker
        ↓
YouTubePlatformAdapter
        ↓
GoogleRefreshTokenProvider
        ↓
YouTube resumable upload
```

`_build_youtube` validates `YouTubeConfig`, composes the live refresh provider
and client with explicit timeouts, and injects `LocalArtifactReader(BASE_DIR)`,
`resolve_pinned_media` and `monotonic` into the existing adapter. Construction
performs no token refresh, HTTP connection, MP4 read or DB query. YouTube requires
no R2 configuration and constructs no staging service. Only actual delivery
acquires a token and submits the governed local MP4 bytes.

The existing operator command remains:

```bash
python manage.py deliver_publication_job <job_id> --confirm-live-delivery
```

This command is documented here only; no live invocation occurred. Its registry
is authoritative: a disabled destination is rejected before claim or provider
invocation. The command delegates to CP-005 without OAuth or HTTP knowledge.
Success remains `PublicationJob.PUBLISHED`, with attempt provider_status `uploaded`.
CLI JSON emits external IDs only through destination-specific full-match
allowlists: Instagram/Facebook `[0-9]{1,255}`, YouTube `[A-Za-z0-9_-]{11}`.
Other destinations and invalid persisted IDs are not echoed. Errors remain
sanitized; transient backoff and terminal uncertainty semantics are unchanged.
Published and failed jobs cannot be manually rerun through this command.

## OAuth boundary

`YouTubeConfig.from_environment()` lazily reads `YOUTUBE_CLIENT_ID`,
`YOUTUBE_CLIENT_SECRET`, and `YOUTUBE_REFRESH_TOKEN` only when explicitly called.
Missing values have no secret defaults. Validation is deferred to explicit live
construction (`create_live_youtube_client`) or an explicit `validate()` call.
No dotenv access, account/channel ID, API key, or database credential storage is
introduced. The factory validates config but does not retain or send credentials;
the runtime composition root configures and injects its `TokenProvider`.

### YT-001C1: explicit refresh-token provider

`create_live_youtube_token_provider(config, timeout_seconds=10)` validates the
existing `YouTubeConfig` and constructs `GoogleRefreshTokenProvider` with
`GoogleOAuthHTTPTransport`. Import, construction and factory execution perform no
network requests or environment reads. YT-001C2 runtime composition explicitly injects
this provider with the OAuth timeout configured above.

Only `get_token()` can initiate refresh. The transport sends exactly one
`POST https://oauth2.googleapis.com/token` with
`Content-Type: application/x-www-form-urlencoded` and these body fields:
`client_id`, `client_secret`, `refresh_token`, `grant_type=refresh_token`.
Credentials never enter the URL/query; no Authorization header is sent.
Verified TLS, a finite positive explicit socket timeout, disabled wire debug,
no redirects/retries/environment proxies, a 64 KiB response limit, JSON object
validation and connection cleanup apply. The socket timeout is not a total
wall-clock deadline.

A successful response must contain a contract-valid `access_token`, exact
`token_type="Bearer"`, and integer `expires_in` between 31 and 2147483647 seconds.
Unknown fields are ignored. The provider creates `OAuthToken` with absolute Unix
expiry `clock() + expires_in` when processing the response, then validates it
through the existing token contract. The injectable clock defaults to `time.time`.
The access token lives only in process memory. Calls reuse the same token object
while more than 30 seconds remain, matching `OAuthToken.validate()`. Near-expired
or expired tokens are discarded and refreshed once per call. A lock serializes
cache access and refresh, so concurrent successful callers share the fresh token.
Failure never returns a stale token or triggers an internal retry. A later
explicit call may try again. There is no scheduler or token persistence; the saved
refresh token remains the source credential.

`get_token()` returns `OAuthToken` or a bounded `YouTubeFailure`, preserving the
existing client's error mapping. Every failure has `Phase.TOKEN` and
`ambiguous=False`. HTTP 400 with structured `invalid_grant`, `invalid_client` or
`unauthorized_client`, and all 401/403 responses map to configuration. Network
failures, 408/429/5xx, malformed/unavailable responses, invalid success payloads
and redirects map to transient. Malformed/unavailable responses use the existing
`network=True` availability indicator; no raw diagnostic is retained. Other
structured OAuth 4xx rejections map to permanent. TOKEN failures never imply
uncertain delivery because session creation and video upload have not started.

Provider, transport and token-result reprs are redacted. Bodies, headers,
credentials and Google `error_description` never enter public errors, logs or
exception chains. Recording tokens remain synthetic and cannot authorize requests.

Future onboarding must obtain consent with:

```text
scope:
https://www.googleapis.com/auth/youtube.upload

offline access:
required to obtain refresh token
```

Browser authorization, authorization-code exchange, Google Cloud configuration,
real token requests and live uploads are outside this implementation.

Config, token and upload session reprs are redacted. Upload HTTP only receives the
access token and places it in the Authorization Bearer header. Client secrets and
refresh tokens never enter upload URLs, requests, logs or diagnostic results.

## Upload contract

Only VIDEO is supported. `YouTubeRequest` requires an explicit title, description,
privacy (`private`, `unlisted`, `public`) and nonempty immutable `bytes` with MIME
`video/mp4`. No privacy default is selected. Title is nonblank, at most 100
characters; description is at most 5000 UTF-8 bytes. Invalid control characters
and angle brackets are rejected. Text is serialized without normalization.

The adapter supplies governed metadata and exact pinned MP4 bytes.
The foundation never reads files, transcodes, rewrites MP4 metadata, or generates
media. This implementation uses a whole immutable byte buffer, not a file or
mutable stream; memory therefore scales with video size. A Short is platform
behavior depending on the uploaded video, not a separate provider operation.

`YouTubeHTTPTransport` performs two explicit, single-attempt calls:

1. POST `https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status`
   with JSON snippet/status and `X-Upload-Content-Type` / `X-Upload-Content-Length`.
2. PUT the exact MP4 buffer to the validated session Location with its exact
   Content-Length and `video/mp4`. A successful JSON response yields only a
   strictly validated 11-character `[A-Za-z0-9_-]` video ID, not a persisted watch URL.

TLS uses the default verified context with hostname checks. A finite positive
socket timeout is mandatory. Responses are bounded to 64 KiB; response length and
JSON content type are validated. The stdlib transport does not follow redirects,
use proxy environment settings, retry, or enable wire logging.

Session URLs are sensitive, redacted, and restricted to HTTPS, exact host
`www.googleapis.com`, exact `/upload/youtube/v3/videos` path, and allowlisted query
keys (`upload_id`, optional `uploadType=resumable` and `part=snippet,status`).
Userinfo, ports, fragments, duplicate parameters, unexpected hosts/routes and
invalid upload IDs fail closed. Protocol variants require a reviewed allowlist
change. Each session is tied to its transport and a fingerprint of the exact
metadata and bytes, and is consumed on its first upload attempt.

This is resumable-session initiation plus one complete byte PUT. Chunk resume,
status probing, persisted session recovery, and automatic retries are deliberately
absent. A 308 response is not followed or treated as successful publication.

## Failure and uncertainty contract

Diagnostics contain only enum phase, bounded HTTP status and boolean indicators.
Classification and retryability come from the existing adapter error taxonomy.
Provider messages, bodies, raw JSON, token responses, session URLs, credentials
and original exception contexts are not retained in public errors.

- Local invalid input: permanent; invalid OAuth configuration: configuration.
- Session/token network errors, 408/429/5xx: transient; 401/403: configuration;
  deterministic other 4xx: permanent.
- An upload connection failure before `request()` proves bytes were not submitted
  and is transient. Once `request()` begins, exceptions are ambiguous.
- A structured upload 4xx rejection whose numeric error code matches the HTTP
  status maps to configuration/permanent/transient (429). A 408, 5xx, redirect,
  malformed response, missing/invalid success ID, or lost response after MP4
  submission maps to `AdapterUncertainError`.

Uncertain delivery requires future reconciliation before any new upload session;
blind retry could create a duplicate video. Token refresh failures alone never
mean a video was published. Provider instances perform no retry or reconciliation.

`RecordingYouTubeTransport` produces deterministic input-derived synthetic IDs and
records only phases/fingerprints. Neither it nor `RecordingTokenProvider` uses IO.

## Offline verification

Run the database-free foundation/OAuth provider/adapter suite or the broader isolated publication regressions:

```bash
.venv/bin/python -m tests.safe.run_youtube_foundation
.venv/bin/python -m tests.safe.run_publication_contracts
.venv/bin/python -m tests.safe.run_publication_contracts --migration-check
git diff --check
```

Both runners disable dotenv loading before Django initialization and block DNS
and socket connections. The foundation runner additionally blocks every database
connection. The broader runner permits only isolated in-memory SQLite and blocks
PostgreSQL; it covers metadata/migration, publication services/review, CP-005,
pinned media, Instagram/Facebook adapters, foundations and runtime/commands.
HTTP connections/responses are injected mocks; credentials are synthetic.
Neither runner requires live services or the full suite.

YT-001B1 validation: 280 tests passed in the broader subset; the original
foundation/blocker runner separately passed 33 overlapping tests. Migration
autodetection, Django system checks and `git diff --check` passed. The full suite
was not run.

YT-001B validation: 107 tests passed in the selected metadata, two-phase client,
foundation, adapter, generic worker and adapter/error subset. The database-free
runner separately passed 65 overlapping tests, including 26 adapter/metadata
regressions. Adapter/CP-005 seam tests used no database; persisted generic worker
and metadata tests used only isolated SQLite `:memory:`. Network and PostgreSQL
were blocked before setup, and dotenv loading was disabled. No migration files
or shared implementation code changed. `git diff --check` passed; full suite not run.

YT-001C1 validation: the database-free foundation runner passed 103 tests,
including 38 OAuth provider tests, foundation, adapter/boundary regressions and
generic registry/error contracts. Network and database guards were never called;
database setup was skipped. Dotenv loading was disabled. Only synthetic credentials
and mocked HTTPS responses were used. System checks and `git diff --check` passed.
The full suite was not run. No runtime registration or live token request occurred.

YT-001C2 validation: 283 tests passed in the broad safe subset, including YouTube
foundation/OAuth/adapter/boundary, runtime and one-shot command, generic
adapter/error contracts, CP-005 worker, Instagram/Facebook regressions and
migration metadata regression. The focused runtime/command run passed 43
(overlapping) tests. Network and PostgreSQL were blocked before Django setup;
dotenv loading was disabled, and only synthetic credentials and in-memory SQLite
were used. Migration autodetection and system checks passed. `git diff --check`
passed. Full suite not run. Production migration, onboarding and live upload
remain unperformed.

## Before future live onboarding

Current OAuth scopes, API endpoint/version requirements, upload Location format,
metadata limits, consent/verification requirements and upload behavior must be
rechecked against official Google/YouTube documentation. No documentation network
requests were made in this offline task. The future scope must separately authorize
production migration, OAuth onboarding and activation of the composed runtime
with exact pinning and explicit persisted privacy metadata.

No worker policy, Facebook/Instagram adapter behavior, R2
staging, scheduler, thumbnail, playlist, analytics, captions, live stream,
delete/update operation, Shorts entity, TikTok or video-generation change is included.
