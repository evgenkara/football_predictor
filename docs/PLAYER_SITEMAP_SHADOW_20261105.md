# Magicscore Player Center — shadow sitemap quality (v1)

**Status:** shadow audit only. It does not change public player URLs, robots, HTML,
published sitemap snapshot, database records, collectors, or external API quotas.

## Evidence and policy

The live page service `web.services.native_player_sections.player_profile`
already combines confirmed native API-Football card identities, profiles, season
stats, `/players/teams` history, saved transfers, and *offline cached* Wikidata.
The classifier examines this **rendered context**, not the latest sparse RAW row.

- `full`: at least one biographical field AND actual season/membership/Wikidata
  career evidence.
- `partial`: biographical OR career evidence, but not both at full depth.
  A transfer alone does not count as a full season.
- `minimal`: verified name, but no biographical/career evidence.
- `unrenderable`: unexpected failure to construct a verified page.

These are editorial evidence labels, **not** Google quality determinations.
No classification alone is permission to use noindex, 404, or remove an address.

## Bounded manual run (AFTER tested web-only rollout)

On the VPS, create a private shadow-only directory (no release code edits):

```bash
install -d -o magicscore -g magicscore -m 750 /var/lib/magicscore/sitemap/quality-shadow-runs
cd /opt/magicscore/app
runuser -u magicscore -- /opt/magicscore/bin/env_exec.py \
  /opt/magicscore/.venv/bin/python manage.py \
  audit_player_sitemap_quality --limit 16 --max-seconds 20 --pause-ms 80
```

To inspect the nine previously identified thin candidates without scanning all IDs:\n\n```bash\nrunuser -u magicscore -- /opt/magicscore/bin/env_exec.py \\\n  /opt/magicscore/.venv/bin/python manage.py \\\n  audit_player_sitemap_quality \\\n  --ids 142203,308460,486640,506451,508366,568183,571550,616241,633604 \\\n  --max-seconds 20 --pause-ms 80\n```\n\nResponse includes `public_total`, `public_snapshot_sha256`, grade counts,
`elapsed_seconds`, `next_after_id`, and a report path. Inspect the report;
use `--after-id <next_after_id>` for the next *manual* bounded batch. No timer
is installed. Each run covers at most 64 profiles and aborts on PostgreSQL
read timeout. Existing run files are never overwritten.

Avoid full-catalog scan on a busy VPS until query cost is measured on a small
run and the owner approves an offline/bounded schedule.

## Data recovery and publication gate

- Published baseline remains `MAGICSCORE_SITEMAP_PLAYERS_SNAPSHOT` (default
  `/var/lib/magicscore/sitemap/players-v1.json`), not the shadow directory.
- The new code never calls `write_player_ids_snapshot`. There is no public
  promotion command; web sitemap behavior is **unchanged**.
- Shadow runs include SHA256 of the complete published ID list; do not mix
  reports with different hashes or overlapping IDs.
- Proposed full/partial-only candidate cannot pass `release_gate` unless the
  classification covers *every published ID*, every grade is valid, and its
  reduction is <=5%. Even a passing gate is **not** an automatic rollout.
- If the published snapshot changes during the audit, start a new versioned
  shadow series instead of overwriting old results.
- Rollback of this shadow feature is simply to stop running the command and,
  if needed, switch the web code back through the standard release mechanism.
  Existing public sitemap files are untouched; shadow output can be archived.

## Local verification

```bash
python manage.py test web.test_player_sitemap_quality web.test_sitemap_snapshot --parallel 1
python manage.py check
git diff --check
```

No provider HTTP, db writes, or VPS changes during code review/testing.
