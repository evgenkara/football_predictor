# FB-001A / FB-001B — Facebook Page delivery foundation and adapter

```text
foundation ✓
platform adapter ✓
runtime registration ✗
live authorization ✗
live publication ✗
```

**FB-001B does not make Facebook live.** No registry entry, runtime flag, worker
change, credentials, migration or live request is included.

Future authorized flow:

```text
PublicationJob
→ CP-005
→ FacebookPlatformAdapter
→ JPEG transport
→ R2MediaStaging
→ graph.facebook.com
→ Facebook Page
```

## Offline platform adapter

`content_engine.delivery.facebook.adapter.FacebookPlatformAdapter` implements the
existing `PlatformAdapter` protocol and declares only FACEBOOK / FEED /
SINGLE_IMAGE. Other destinations, placements and media kinds fail before IO.

The adapter accepts the authoritative `PublicationPackage`; its default resolver
is the existing `resolve_pinned_media`, which revalidates against the persisted
job. Tests can inject a deterministic resolver. Exactly one pin must match the
package path, and source bytes must match its SHA-256 before staging. There is no
filename discovery or fallback. `LocalArtifactReader` now lives in the shared
`content_engine.delivery.artifacts` module; the Instagram adapter retains its
public compatibility import and unchanged reader behavior.

PNG masters use the existing in-memory `create_jpeg_derivative` with the unchanged
`instagram-jpeg-v1` policy. JPEG pins pass their verified original bytes through
without conversion. No master or derivative is written by the adapter. The
current persisted graphic resolver emits PNG pins; JPEG transport support does
not extend the existing publication model or artifact schema.

`MediaStaging` is injected; the adapter does not import or construct R2. Staging
must preserve source, transport identity, transport SHA and media type, supply a
public HTTPS URL, and retain more than the full delivery budget at validation.
The caller explicitly supplies a finite positive delivery timeout strictly below
`DELIVERY_LEASE_DURATION`; staging TTL must exceed it. Deadlines are checked
before staging and before the single `publish_image` invocation. As with the
Instagram adapter, deadline checks do not interrupt blocking dependencies: future
runtime wiring must bound staging/client IO within that budget. No polling occurs.

The persisted caption is passed unchanged. A strictly valid `FacebookPost.id`
becomes the stable external publication ID with status `published`; no external
URL is inferred. Confirmed success attempts revoke and returns
`staging_cleanup=complete|deferred`; cleanup failure cannot undo publication.
Permanent/configuration/capability failures revoke any returned staging lease.
Transient and uncertain failures retain staging until TTL, following the existing
Instagram precedent; uncertain delivery is never automatically retried.

Typed Facebook failures retain only their existing sanitized diagnostics.
Untrusted dependency errors before publish retain safe taxonomy (unknown errors
are permanent); after publish invocation they become uncertain. Raw exception
text and chaining are discarded.

## Configuration and operator onboarding

Explicit `FacebookConfig.from_environment()` reads only:

| Variable | Contract |
| --- | --- |
| `FACEBOOK_PAGE_ACCESS_TOKEN` | Required Page Access Token, no default; printable ASCII without whitespace |
| `FACEBOOK_PAGE_ID` | Required ASCII numeric Page ID, 1–64 digits |
| `FACEBOOK_API_VERSION` | Required explicit `vXX.X`; no version fallback |

Direct construction validates too. Importing provider modules does not read these
variables. Config repr is `FacebookConfig(<redacted>)`. No app secret is needed by
these operations. No token is stored in the database, URL, query, logs or errors.

The token must be a **Facebook Page Access Token for the configured Page**,
not an Instagram token or a User token. Obtaining it is a separate operator
onboarding step through the Facebook Page access flow. Offline syntax validation
cannot prove token type, Page ownership or permissions; operators must supply the
correct token. OAuth/token acquisition and App Review are outside FB-001A.

Operator prerequisites: appropriate Page access and permissions
`pages_show_list`, `pages_read_engagement`, `pages_manage_posts`. The concrete
live-access mode for our own Magicscore Page, version availability and granted
permissions will be verified by a separately authorized manual smoke-test before
runtime activation. No live access was verified in FB-001A.

## Operations and transport

An explicitly injected `FacebookTransport` keeps the client independent of ORM,
PublicationJob and R2. `RecordingFacebookTransport` is deterministic and offline;
its numeric synthetic IDs are not proof of publication or remote idempotency.

* `get_page_profile()` → `FacebookPageProfile`: read-only
  `GET https://graph.facebook.com/{api_version}/{page_id}?fields=id,name`.
  Returned ID must match the configured Page; profile name is hidden from repr.
* `publish_image(image_url=..., caption=...)` → `FacebookPost`: SINGLE_IMAGE
  `POST https://graph.facebook.com/{api_version}/{page_id}/photos`, form fields
  `url`, `caption`, `published=true`. Returns the strictly validated numeric photo
  `id`; optional feed `post_id` is not inferred or used as the photo ID.

Both use an `Authorization: Bearer` header. Public HTTPS media validation reuses
the existing delivery validator without fetching the URL or connecting R2.
Caption text is preserved by UTF-8 form encoding. No carousel, Reel, ordinary
video, text-only post, scheduling, comments or analytics operations exist.

`create_live_facebook_client(config, timeout_seconds=...)` constructs explicitly;
only `execute()` can start network IO. HTTP uses the fixed `graph.facebook.com`
host, verified TLS, a required finite positive timeout, no environment proxies,
redirects, hidden retries or wire logging, and a 1 MiB response limit. JSON must
be an object and success values must match the typed response contract.

## Sanitized failures and uncertainty

Errors retain only typed bounded status/code/subcode, operation, classification
and transient indication; internal boolean flags record transport certainty.
Graph messages, raw bodies, URLs, headers, tokens, arbitrary Graph types and
provider exception text are discarded, including exception chaining.

| Signal | Classification |
| --- | --- |
| 401/403 or Graph auth/permission codes 10/102/190/200 | configuration |
| 408/429/5xx, transient flag or network failure | transient |
| Deterministic request/provider rejection | permanent |
| Publish may have reached Meta and result is ambiguous | uncertain (takes precedence) |

For publication, a structured 4xx Graph rejection with a valid error code,
excluding 408 and contradictory success IDs, confirms failure (429 remains
transient). A 5xx/408, redirect, unstructured rejection, invalid success ID,
malformed/oversized response, or exception after `request()` begins is uncertain.
Network failure proven to occur before `request()` starts is transient. Unknown
injected transport exceptions/network failures during publish are conservative:
uncertain. Profile failures do not imply publication uncertainty.

`AdapterUncertainError.retryable` is false: publication may already exist.
Operator reconciliation must precede another attempt. This foundation implements
neither retries nor reconciliation nor runtime activation.

## Offline validation

Focused tests: `tests.safe.test_facebook_foundation` and
`tests.safe.test_facebook_adapter`. Foundation and adapter unit cases use
SimpleTestCase (no database); the authoritative resolver integration case uses
only in-memory SQLite. Generic adapter and Instagram regression modules also use
isolated SQLite where required. Run under `config.settings_test` with `dotenv.load_dotenv` patched
out **before Django setup**, and socket connection/DNS/send entry points blocked
before imports. All HTTP responses and credentials are synthetic. Do not invoke
production settings, collectors, or the full suite for this task.

Reproducible focused command from the repository root:

```bash
.venv/bin/python - <<'PY'
import os
from contextlib import ExitStack
from unittest.mock import patch
with ExitStack() as stack:
    stack.enter_context(patch('dotenv.load_dotenv', return_value=False))
    for target in ('socket.create_connection', 'socket.getaddrinfo',
                   'socket.socket.connect', 'socket.socket.connect_ex',
                   'socket.socket.sendto'):
        stack.enter_context(patch(target, side_effect=AssertionError('Network forbidden')))
    os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings_test'
    from django.core.management import execute_from_command_line
    execute_from_command_line(['manage.py', 'test', 'tests.safe.test_facebook_foundation',
                               'tests.safe.test_facebook_adapter',
                               'tests.safe.test_platform_adapters',
                               'tests.safe.test_instagram_foundation',
                               'tests.safe.test_instagram_live',
                               '--settings=config.settings_test', '--verbosity=2'])
PY
```
