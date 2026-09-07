# TT-001A: public media staging

Two independent R2 paths:

| Configuration | Storage/access | Consumer |
| --- | --- | --- |
| Existing `R2_*` | Private bucket, temporary presigned URLs | Instagram/Facebook |
| `TIKTOK_R2_*` | `magicscore-tiktok-staging`, public verified custom domain | Future TikTok Accounts API |

TikTok configuration is read only when explicitly requested or constructing
`TikTokPublicMediaStaging` without a config. Required variables:
`TIKTOK_R2_ACCESS_KEY_ID`, `TIKTOK_R2_SECRET_ACCESS_KEY`, `TIKTOK_R2_ENDPOINT`,
`TIKTOK_R2_BUCKET_NAME`, and `TIKTOK_MEDIA_BASE_URL=https://media.magicscore.pro`.
There is no fallback to `R2_*`, dotenv loading, or credential example.
Origins are validated syntactically without DNS/network lookups; operators must
configure their verified public domain and trusted R2 endpoint.

`content_engine.delivery.tiktok.staging.TikTokPublicMediaStaging.stage(media)`
accepts only nonempty `video/mp4` `TransportMedia`, uploads its exact bytes with
`ContentType=video/mp4` and `CacheControl=no-store`, and returns immutable
`TikTokStagedMedia`. It does not inspect codecs, transcode, or modify master files.
The key is `tiktok/v1/<256-bit random identity>.mp4`, independent of filenames,
teams, matches and content hashes. A fresh stage gets a fresh URL; used identities
cannot be reopened within an instance. No ACL or presigning is used.

The result retains the pinned source, transport identity/hash, media type, key,
URL, staging timestamp and **logical** `cleanup_after` deadline. Default cleanup
TTL is ten minutes, configurable in whole seconds from one second to one hour.
This is deliberately not the private `StagedMedia`/`MediaStaging` expiry contract:
**the public URL can remain available after its deadline until actual deletion**.

Keep the staging instance for the entire operation. Call `revoke(result.identity)`
for explicit deletion; periodically call `cleanup()` for overdue known objects,
including after failed PUTs. Missing objects and repeated revoke are successful.
Failed deletes retain their leases for a later explicit cleanup attempt. Unknown
identities never trigger deletion. There is no listing or bucket-wide cleanup.

Lease bookkeeping and used identities are process-local and lost on restart;
another instance cannot recover/revoke these objects. Cloudflare bucket lifecycle
under `tiktok/` is the external crash/restart fallback, not a substitute for explicit
deletion. No scheduler, persistent index or restart recovery is wired here.

The dedicated SDK factory uses explicit credentials, bounded connect/read timeouts,
one attempt, no environment proxies, and a guard before botocore's S3 redirector.
Injected clients must honor the same transport policy. Errors reuse the existing
safe R2 classification and adapter taxonomy, with idempotent missing-object cleanup;
no SDK exception text, response body or exception chain is exposed. Failed staging
never means uncertain TikTok publication: no publication API is called.

Tests use synthetic configuration, fake S3 or scripted SDK HTTP responses and
socket/DNS/dotenv guards. No real R2 integration test is part of this task.
TikTok HTTP/OAuth, credentials for TikTok apps/accounts, domain verification API,
registry, PublicationJob adapters, workers and database changes remain out of scope.
