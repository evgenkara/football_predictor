# YouTube delivery foundation — YT-001A

**Foundation only. Runtime disabled. OAuth onboarding not performed. No live upload.**

## YT-001B status: blocked on governed metadata

```text
foundation             ✓
platform adapter       ✗ (blocked; not implemented)
runtime composition    ✗
OAuth onboarding       ✗
live upload            ✗
```

YT-001B performs no live upload.

At baseline `8489f1fcdc013b27338db4fffed895c285aedd19`,
`PublicationJob.Destination.YOUTUBE` and `Placement.REEL` exist, but
`PublicationPackage` carries only `caption` for publication text. The real
`build_publication_package()` mapper supplies neither a separate title nor
governed privacy. `YouTubeConfig` contains only OAuth credentials. Captions may
contain newlines or exceed the title limit; using a filename, splitting or
truncating the caption would invent publication semantics. There is no authorized
source for privacy, and no implicit `public` (or other privacy) default is added.

Per the task's explicit stop condition, no adapter is implemented and no model,
package schema or runtime is changed. `tests/safe/test_youtube_adapter.py`
documents this blocker using the real package builder with persistence mocked;
these are characterization tests, not evidence of adapter acceptance or delivery.

The intended path remains future work:

```text
PublicationJob
→ future runtime
→ YouTubePlatformAdapter
→ exact pinned MP4 (resolve_pinned_media → LocalArtifactReader)
→ YouTubeClient
→ resumable upload
→ YouTube
```

Continuation requires an explicitly authorized persisted title/privacy contract
and its mapping into the governed package. Exact path/SHA verification, direct
unchanged MP4 bytes, YOUTUBE/VIDEO/REEL capabilities and safe result mapping remain
unimplemented. No R2, staging, presigned URLs or transcoding is introduced.

The foundation also exposes a single `upload_video(request)` call, without a
deadline hook between token acquisition, session creation and byte upload. Its
socket timeout is not a total delivery deadline. A future adapter must resolve
that boundary to enforce CP-005's delivery budget without accessing private
client internals. Foundation upload-phase transient errors must be treated
conservatively when the consumed session cannot survive worker attempts;
ambiguous uploads must remain terminal uncertain, with no blind session retry.
No worker policy, client API or durable session persistence is changed here.

```text
PublicationPackage
      ↓
future YouTubePlatformAdapter
      ↓
exact pinned MP4
      ↓
YouTubeClient
      ↓
OAuth access token
      ↓
resumable upload
      ↓
YouTube
```

The provider package has no ORM imports or publication job logic. It reuses the
CP-004/005 adapter error classes. Existing delivery package initialization still
uses the project's Django application context; this task does not change shared
imports. Nothing registers this provider with the runtime or registry.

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

Run only the focused suite and existing generic error contract tests:

```bash
.venv/bin/python -m tests.safe.run_youtube_foundation
git diff --check
```

The runner disables dotenv loading before Django initialization and blocks DNS,
socket connections, and database connection establishment. Tests use
`SimpleTestCase`; no database is created or queried. HTTP connections/responses
are injected mocks. No real credentials, external requests or full suite are used.

## Before future live onboarding

Current OAuth scopes, API endpoint/version requirements, upload Location format,
metadata limits, consent/verification requirements and upload behavior must be
rechecked against official Google/YouTube documentation. No documentation network
requests were made in this offline task. The future scope must separately authorize
OAuth onboarding, implement the refresh provider, and add an adapter with exact
pinning and explicit persisted privacy metadata.

No worker, runtime, registry, Facebook/Instagram adapter, R2 staging, model,
migration, scheduler, thumbnail, playlist, analytics, captions, live stream,
delete/update operation, Shorts entity, TikTok or video-generation change is included.
