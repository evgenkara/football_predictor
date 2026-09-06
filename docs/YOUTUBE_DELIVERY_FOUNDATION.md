# YouTube delivery foundation — YT-001A / YT-001B1 / YT-001B

**Offline adapter implemented. Runtime disabled. OAuth onboarding not performed. No live upload.**

## YT-001B: platform adapter implemented

```text
foundation                 ✓
governed metadata          ✓
two-phase client           ✓
platform adapter           ✓
runtime composition        ✗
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
the existing publication resolver and CP-005 lease constant. It adds no runtime
registry entry, enable flag, staging or transcoding.
Its capabilities are YOUTUBE / SHORT / VIDEO with exact pinned MP4 bytes.

## OAuth boundary

`YouTubeConfig.from_environment()` lazily reads `YOUTUBE_CLIENT_ID`,
`YOUTUBE_CLIENT_SECRET`, and `YOUTUBE_REFRESH_TOKEN` only when explicitly called.
Missing values have no secret defaults. Validation is deferred to explicit live
construction (`create_live_youtube_client`) or an explicit `validate()` call.
No dotenv access, account/channel ID, API key, or database credential storage is
introduced. The factory validates config but does not retain or send credentials;
the future composition root must configure and inject its `TokenProvider`.

`TokenProvider.get_token()` returns a short-lived `OAuthToken` with absolute Unix
expiry, or a bounded `YouTubeFailure` for the TOKEN phase. It represents a future
offline/refreshable OAuth flow. The provider must obtain a fresh token before
upload; tokens with less than 30 seconds remaining are rejected locally. There
is no onboarding, token acquisition/exchange implementation, token scheduler,
or token persistence here. Refresh rejection maps to configuration; refresh
network/5xx maps to transient, never uncertain delivery. Recording tokens are
fixed synthetic values with no authorization capability.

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

Run the database-free foundation/adapter suite or the broader isolated publication regressions:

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

## Before future live onboarding

Current OAuth scopes, API endpoint/version requirements, upload Location format,
metadata limits, consent/verification requirements and upload behavior must be
rechecked against official Google/YouTube documentation. No documentation network
requests were made in this offline task. The future scope must separately authorize
OAuth onboarding, implement the refresh provider, and compose the adapter in runtime
with exact pinning and explicit persisted privacy metadata.

No worker policy, runtime registration, Facebook/Instagram adapter behavior, R2
staging, scheduler, thumbnail, playlist, analytics, captions, live stream,
delete/update operation, Shorts entity, TikTok or video-generation change is included.
