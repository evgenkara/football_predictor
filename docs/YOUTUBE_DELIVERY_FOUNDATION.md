# YouTube delivery foundation — YT-001A / YT-001B1

**Foundation only. Runtime disabled. OAuth onboarding not performed. No live upload.**

## YT-001B1: metadata and deadline blockers resolved

```text
governed title          ✓
governed visibility     ✓
package metadata        ✓
two-phase upload client ✓
platform adapter        still blocked/not implemented (separate YT-001B task)
runtime                 ✗
live OAuth              ✗
```

The two foundation blockers are resolved. Adapter implementation and runtime
composition remain separate, explicitly authorized future work. No upload,
OAuth onboarding or token exchange was performed.

### Governed publication metadata

```text
ContentItem.title
→ snapshotted into PublicationJob.title_text at intent creation
→ immutable after approval
→ PublicationPackage.title
→ future YouTube title

PublicationJob.visibility
→ PublicationPackage.visibility
→ future YouTube privacyStatus

PublicationJob.caption_text
→ PublicationPackage.caption
→ future YouTube description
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
# Future adapter regains control and checks the CP-005 deadline here.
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
The API provides the deadline boundary; future adapter code must enforce it.
Socket timeout alone is still not a total delivery deadline.

Token/session failures keep their existing configuration/permanent/transient
classification and never imply publication uncertainty. Once byte submission may
have occurred, ambiguous outcomes and unknown upload exceptions remain terminal
`uncertain_delivery`, with no blind retry. The existing narrower transport proof
of failure before byte submission retains its transient classification.

The provider package has no ORM imports or publication job logic. The shared
metadata validator is pure Python. No YouTubePlatformAdapter, runtime registry
entry, enable flag, staging or transcoding is introduced. Future adapter
capabilities must use YOUTUBE / SHORT / VIDEO and exact pinned MP4 bytes.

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

The future adapter must supply persisted metadata and exact pinned MP4 bytes.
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

Run the foundation-only suite or the broader isolated publication regressions:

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

## Before future live onboarding

Current OAuth scopes, API endpoint/version requirements, upload Location format,
metadata limits, consent/verification requirements and upload behavior must be
rechecked against official Google/YouTube documentation. No documentation network
requests were made in this offline task. The future scope must separately authorize
OAuth onboarding, implement the refresh provider, and add an adapter with exact
pinning and explicit persisted privacy metadata.

No worker policy, runtime registration, Facebook/Instagram adapter behavior, R2
staging, scheduler, thumbnail, playlist, analytics, captions, live stream,
delete/update operation, Shorts entity, TikTok or video-generation change is included.
