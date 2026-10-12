# Magicscore Stage 2E release report

Date: 2026-10-08

## Decision

The clean Stage 2A-D application release candidate is commit
`952d681f7938466cbd59e3e3eaa40100795a947c` on branch
`release/magicscore-stage2e-20261008`. It is based directly on the current
production application release, `6220db09b91fc3c1f6b84a6ea88aef99c351a609`
(`product2-6220db09b91f` on the VPS).

Product application release: **GO with operator approval and the documented
pre/post-deployment checks**. No deployment was performed. The unattended
API-Football +45-day collector remains **NO-GO** and still defaults to +8 days.
The Product export/sync is a separate, provider-free operation: a reviewed
45-day opt-in is prepared but was not installed or activated.

The reproducible release archive is:

- `/tmp/magicscore-952d681f7938466cbd59e3e3eaa40100795a947c.tar.gz`
- size: 3.2 MiB, 815 archive entries
- SHA-256: `1e880eac39483d8c3f6026460c427cc018372e76a8bb63a08526b62809b41120`

The original `web-foundation-v1` worktree and its unrelated research,
experimental, generated and untracked files were not reset, cleaned or staged.

## Included product changes

The release contains 41 explicitly staged files (4,797 insertions, 201
deletions). No broad staging or cleanup command was used.

### Public product and UI

- `web/services/match_center.py`
- `web/services/team_center.py`
- `web/services/media.py`
- `web/team_views.py`
- `web/views.py`
- `web/templates/web/home.html`
- `web/templates/web/match_detail.html`
- `web/templates/web/includes/match_lineup.html`
- `web/templates/web/team_detail.html`
- `web/static/web/home-product2.css`
- `web/static/web/magicscore-premium.css`
- `web/static/web/match-center.css`

These are the Stage 2 lineup, compact-event, seven-day calendar, Team Center,
standings/bracket, squad and unified-media changes. Stage 2A is already present
in the production baseline. Existing indexed URL patterns, SEO routes and
prediction/odds behavior are unchanged.

### Fixture integrity, API and safe collection

- `api/v1/serializers.py`
- `api/v1/views.py`
- `data_collector/api_football/global_collector.py`
- `data_collector/management/commands/sync_api_football_recent.py`
- `scripts/api_football_unattended.sh`
- `scripts/magicscore_product_sync_push.sh`
- `web/services/product_integrity.py`
- `web/management/commands/audit_product_integrity.py`
- `deploy/systemd/magicscore-product-sync.service.d/45-day.conf`

The provider collector remains bounded to +8 days unless explicitly opted in.
The Product sync script retains its safe 14-day fallback and validates an
explicit 14-60 day horizon. The new systemd drop-in selects 45 days explicitly;
it is a release artifact only and has not been installed. Product export does
not make provider API requests.

### Logo verification and fallback

- `web/services/logo_audit.py`
- `web/management/commands/audit_team_logos.py`
- `web/data/unavailable_team_logos.json`
- `requirements.txt` (adds only the Pillow runtime dependency)

The auditor is read-only, streams/aggregates database work, caps network probes
at 100, enforces at least one second between requests, validates status/MIME/
image bytes/dimensions, hashes content, detects known and repeated placeholders,
and reuses a seven-day JSONL checkpoint. `--scope public --limit N` prioritizes
teams by fixture display frequency using database-side aggregation.

### Tests, packaging and documentation

- `api/test_product_api_v1.py`
- `data_collector/tests/test_api_football_recent.py`
- `predictions/test_product_sync.py`
- `tests/safe/test_stage2d_release_safety.py`
- `web/test_home.py`
- `web/test_match_center.py`
- `web/test_logo_audit.py`
- `web/test_product_integrity_command.py`
- `web/test_stage2_integrity.py`
- `web/test_stage2c_integrity.py`
- `deploy/magicscore_release_deploy.sh`
- `web/management/__init__.py`
- `web/management/commands/__init__.py`
- `docs/product_v2/stage2b_report.md`
- `docs/product_v2/stage2c_report.md`
- `docs/product_v2/stage2d_report.md`

The deploy preflight now requires the logo runtime, registry, audit command,
cached asset and dependency manifest rather than allowing a partial release.

## Product synchronization reconciliation

### Local canonical set

At the fixed Stage 2D cutoff (`2026-10-08T19:30:00Z`), the controlled six
requests created 1,918 fixtures. All 1,918 canonical IDs and 1,918 distinct
API-Football identities remain present. The exact sorted manifests are:

- canonical IDs: 1,918 rows, numeric range 1,512,124-1,514,041, SHA-256
  `cd8031f95f5dc16d9a71262cd622db06294c3cd3ce6d4581f1a7c0c0498ae532`
- provider fixture IDs: 1,918 distinct rows, SHA-256
  `c3429b67d32dd799b4aa5400700360ff8a57274e117ab3c7782a6c11f93ffecc`

The IDs are identified by `created_at >= 2026-10-08T19:31:00Z`, kickoff after
the fixed cutoff and at or before +45 days, joined to the unique
`api_football` external identity. There were no canonical/provider duplicates
or identity conflicts in that set. Existing match totals grew by exactly 1,918.

### Remote Product data

The pre-existing sync timer imported three additive 45-day payloads at 22:41,
22:46 and 22:52 EEST. Those payloads contained 8,451-8,452 matches; the local
45-day export contained all 1,918 new canonical IDs. Later 14-day exports do not
delete the already imported distant records.

Independent public reconciliation found:

- Kyiv Product day 2026-10-19: local and public API both returned all 165 IDs;
  sorted-set SHA-256 matched at
  `ae3bb820e478d40e81011e8d3aaec543e2e796c0b539c64b6ef8d29c763c3d17`.
- Kyiv Product day 2026-11-09: local and public API both returned all 47 IDs;
  sorted-set SHA-256 matched at
  `3a3505d1b1bfc45ad5b240ca64f6e8cd4108e8bc1a3e370d8923f1674287ecd1`.
  This includes the complete 46-fixture +32-day batch plus one existing row.
- Five +32-day fixtures (`1514003`, `1514004`, `1514022`, `1514024`,
  `1514029`) matched canonical ID, kickoff, scheduled status and home/away IDs
  individually through the public match-detail API.
- Public responses were dynamic (`cf-cache-status: DYNAMIC` and current
  `generated_at`), so an old page/API cache did not explain the results.

The public list endpoint has a hard 500-row daily response limit, and the
restricted sync account has no database/journal privilege. Consequently, an
independent public exact-set proof for the >500-row October 18/24 batches would
require about 1,600 individual requests and was intentionally not performed.
The import logs, exact local 45-day payload check, two complete public date-set
checks and distant metadata sample provide the bounded evidence. No destructive
remote cleanup was attempted.

The VPS application symlink still points to production baseline
`/opt/magicscore/releases/product2-6220db09b91f`. Its Team API route therefore
does not yet expose the Stage 2 Team Center contract; this is expected until the
application release and is a required post-deployment smoke check.

### 14-day versus 45-day configuration

- Current installed Product-sync service declares no explicit horizon and thus
  uses the script's safe 14-day fallback.
- The selected release configuration is the reviewed drop-in
  `MAGICSCORE_PRODUCT_SYNC_FUTURE_DAYS=45`.
- Installing that drop-in widens only Product export/import. It does not call
  API-Football and does not change fixture discovery.
- `API_FOOTBALL_RECENT_DAYS_FORWARD` remains +8 by default. No new timer was
  created, enabled, restarted or activated.

## Real logo verification

Population measurements:

- canonical teams referenced by public matches: 28,450
- active display population (-90 through +45 days): 10,616
- teams with future fixtures through +45 days: 7,693

The earlier exhaustive metadata classification remains:

| Category | Teams | Share of 28,450 |
| --- | ---: | ---: |
| Curated, identity/rights-verified emblem | 1 | 0.004% |
| Verified national flag fallback | 0 | 0.000% |
| Confirmed generic provider placeholder | 144 | 0.506% |
| Confirmed broken response | 0 | 0.000% |
| No usable provider identity/source | 406 | 1.427% |
| Unverified provider-logo candidate | 27,899 | 98.063% |

Stage 2E performed a bounded network audit of the 60 most frequently displayed
teams. Results: 60/60 HTTP-successful, valid image MIME, decodable image and
non-placeholder content; 60 distinct hashes; zero repeated hashes, known
placeholders, 404/403/429 responses, invalid MIME, broken images or missing
sources. The immediate rerun consumed zero requests, proving checkpoint reuse.
The persistent checkpoint is
`var/logo-audit/stage2e-public.jsonl` in the preserved source worktree.

These 60 results verify current image availability, not rights clearance or the
entire population. They remain `UNVERIFIED` until the trusted canonical identity
and usage permission are curated. Therefore the report does not extrapolate
60/60 to 28,450 teams and does not relabel provider candidates as genuine
coverage. A previous bounded pilot independently detected ten identical generic
placeholder responses by content hash, demonstrating that placeholder hashing
works even when URLs differ.

The unified resolver is used by homepage fixtures, match details, Team Center,
standings and cup brackets. Only the one curated hosted emblem is counted as
fully genuine/verified; initials/brand placeholders are never counted as logo
coverage.

## Validation results

- Clean release tree product gate: **185/185 passed** (`web`, `api`, Product
  sync, recent collector and release-safety suites). Assertions include exact
  canonical fixture-ID sets, timezone boundaries, statuses, no truncation,
  standings/cups, lineups/events, responsive contracts, SEO/indexed URLs and
  Product export/import compatibility.
- Focused logo and release-safety rerun: **18/18 passed**.
- `makemigrations --check --dry-run`: no changes.
- Migration plan: all migrations applied; no release migration is added.
- Django checks embedded in the test gates: pass.
- `check --deploy` against the local development `.env`: only the five expected
  local security-setting warnings (DEBUG/HSTS/SSL redirect/secure cookies).
  Production values remain an operator preflight item.
- `collectstatic --dry-run --noinput`: pass.
- Python compilation, shell syntax and `git diff --check`: pass.
- Release archive is 3.2 MiB, below the deployer's 50 MiB limit.
- Browser rendering was not claimed: no browser surface was available. Mobile
  and overflow contracts passed automated tests; visual design was already
  product-owner approved.

### Inherited, non-release failures

The three previously documented prediction-research failures remain external to
this release: two stale corpus-count assertions and one untracked Official Pick
test expecting the obsolete 0.700 threshold instead of the tracked 0.650
contract. The release contains no prediction algorithm, threshold, model,
research-policy or odds-pipeline change.

A wider collector sweep also showed three quota-budget assertion failures (one
failure, two errors). The exact six-test class produces the same three failures
on untouched production baseline `6220db0`; this proves they are inherited
quota-test drift, not Stage 2E behavior. The scoped recent-collector and release
safety suites are green.

Local PostgreSQL stopped twice between independent validation commands without
a shutdown/OOM entry in the accessible PostgreSQL log. A non-destructive service
start restored it each time, and all database-backed gates completed. Disk and
memory remained healthy. This host-level recurrence should be monitored but did
not alter the release contents or production VPS database.

## Deployment plan (not executed)

Run only after explicit approval. On the source host:

```bash
RELEASE_SHA=952d681f7938466cbd59e3e3eaa40100795a947c
RELEASE_TREE=/tmp/magicscore-stage2e-release
RELEASE_ARCHIVE=/tmp/magicscore-${RELEASE_SHA}.tar.gz

git -C "$RELEASE_TREE" status --short
git -C "$RELEASE_TREE" archive \
  --format=tar.gz \
  --output="$RELEASE_ARCHIVE" \
  "$RELEASE_SHA"
sha256sum "$RELEASE_ARCHIVE"
scp "$RELEASE_ARCHIVE" <approved-production-admin>@173.212.235.213:/tmp/
```

On the VPS as an approved administrator:

```bash
RELEASE_SHA=952d681f7938466cbd59e3e3eaa40100795a947c
RELEASE_ARCHIVE=/tmp/magicscore-${RELEASE_SHA}.tar.gz

sha256sum "$RELEASE_ARCHIVE"
sudo /opt/magicscore/bin/deploy_magicscore.sh \
  "$RELEASE_SHA" \
  "$RELEASE_ARCHIVE"
```

The deployer validates archive paths and required files, installs dependencies,
runs checks, collects static assets inside the release, creates a PostgreSQL
backup, runs migrations, atomically changes `/opt/magicscore/app`, verifies
Gunicorn/nginx, and executes public API/SEO smoke checks. There are no new
migrations, so the database step should be a no-op after backup.

With separate approval, install the explicit 45-day **Product-sync** setting on
the source host; this does not enable a new timer:

```bash
sudo install -d -o root -g root -m 755 \
  /etc/systemd/system/magicscore-product-sync.service.d
sudo install -o root -g root -m 644 \
  /tmp/magicscore-stage2e-release/deploy/systemd/magicscore-product-sync.service.d/45-day.conf \
  /etc/systemd/system/magicscore-product-sync.service.d/45-day.conf
sudo systemctl daemon-reload
sudo systemctl show magicscore-product-sync.service -p Environment
```

Do not change `football-api-unattended.service`; its +8-day discovery default is
intentional.

## Post-deployment smoke checklist

1. Confirm `/opt/magicscore/DEPLOYED_RELEASE` equals the release SHA and the web
   service is active.
2. Confirm homepage, privacy/cookies, robots and all sitemap endpoints return
   their expected status; legacy article URLs remain 410.
3. Verify seven homepage days and timezone date boundaries.
4. Open representative desktop/mobile lineup, compact event, standings and cup
   bracket pages; check overflow and missing-data fallbacks.
5. Verify `/api/v1/teams/8832/` and the corresponding Team Center page now
   include canonical fixture `1514003`; verify other previously empty teams.
6. Compare canonical IDs with Product API and rendered `data-match-id` values.
7. Confirm fixture `1514003` remains scheduled at
   `2026-11-09T21:00:00Z`, home 8832, away 8774.
8. Verify logos/fallbacks on homepage, match, Team Center, standings and bracket
   surfaces; do not count fallback initials as real logos.
9. Inspect application and import logs, then repeat public smoke after cache
   expiry. Do not purge or delete the additive Product rows.

## Rollback

The deployer automatically restores the previous application symlink on failed
readiness or public smoke. For a separately approved manual code/static rollback
on the VPS:

```bash
PREVIOUS_RELEASE=/opt/magicscore/releases/product2-6220db09b91f

sudo systemctl stop magicscore-web.service
sudo ln -s "$PREVIOUS_RELEASE" /opt/magicscore/.app-rollback-stage2e
sudo mv -Tf \
  /opt/magicscore/.app-rollback-stage2e \
  /opt/magicscore/app
sudo systemctl start magicscore-web.service
sudo systemctl --no-pager --full status magicscore-web.service
```

No automatic database restore is required or recommended because this release
adds no migration. Preserve the deployer's backup and investigate before any
database restoration. The already imported Product fixtures are additive data
and must not be destructively removed as part of code rollback.

To revert the optional 45-day Product-sync configuration (only if it was later
approved and installed):

```bash
sudo mv \
  /etc/systemd/system/magicscore-product-sync.service.d/45-day.conf \
  /etc/systemd/system/magicscore-product-sync.service.d/45-day.conf.disabled
sudo systemctl daemon-reload
sudo systemctl show magicscore-product-sync.service -p Environment
```

This returns the next Product sync to the validated 14-day fallback without
deleting any remote Product data and without changing provider discovery.
