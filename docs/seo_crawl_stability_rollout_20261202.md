# Magicscore — SEO / origin stability rollout (2026-12-02)

## Scope and assumptions

- A distributed calendar URL flood saturated the Gunicorn queue (2047/2048).
  Initial origin guard: aggregate 2 req/s, burst 4, at most 2 concurrent
  tournament or query-filtered homepage requests. No client-IP or Googlebot
  exemptions. Excess requests receive 429 before Gunicorn. The rate is a
  conservative starting point for the observed three synchronous workers,
  not a capacity benchmark. Keep the existing Cloudflare Managed Challenge
  during rollout; tune it only after origin metrics and actual user navigation
  are confirmed healthy. Gunicorn's worker settings are unchanged.
- The ordinary catalogue, favorites and match header have real clean links;
  the calendar and match back action are native GET forms. Same-tab click
  on a tournament carries selected date/timezone without changing href;
  a new tab or JS-disabled link opens the clean hub (the calendar still works).
- Clean tournament hub is indexable with its own title, canonical and linked
  fixtures even on empty days. Date/timezone filters remain functional with
  noindex,follow. Do not immediately disallow these already discovered URLs
  in robots.txt: Google needs to see the noindex. No redirect of valid
  historic user bookmarks to an unrelated day.
- Three bounded focus sitemap cohorts: active tournaments ±120 days,
  recent/forthcoming matches −7/+14 days (exclude cancelled/abandoned),
  native players with a saved season record, verified name/ID and bio
  evidence. The player SQL is conservative, not an exhaustive content audit.
  Existing static, match, team and player archive maps are retained.
  Focus children intentionally overlap archive match/player URLs; use
  their GSC sitemap filters for tracking. Google does not guarantee crawl
  order or indexing; avoid fake sitemap priority or lastmod values.
- Snapshot refresh runs under the existing six-hour timer; optional focus
  snapshot is generated from the local VPS DB with a per-statement timeout.
  HTTP/provider quota and product DB changes = 0. Existing focus and complete
  archive remain available if the next optional focus refresh fails.

## 1. On workstation: fetch and prepare a clean detached worktree

Do not change the live collector checkout, start a collector, or copy secrets.

```bash
cd /data/projects/football_predictor
git fetch origin fix/seo-crawl-stability-20261202
git worktree add --detach /data/staging/magicscore-seo-20261202 origin/fix/seo-crawl-stability-20261202
cd /data/staging/magicscore-seo-20261202
git rev-parse HEAD
/data/projects/football_predictor/.venv/bin/python scripts/magicscore_seo_release_gate.py --env-file /data/projects/football_predictor/.env
```

The gate checks Django, all web/API tests in a unique disposable test DB, all
web JavaScript syntax and tests, and Nginx installer unit tests. Stop on any
failure. Review the resulting exact SHA before merging the PR.

## 2. Independent origin guard (may precede application release)

Check the actual runtime first:

```bash
ssh root@173.212.235.213 'readlink -f /opt/magicscore/app; systemctl is-active magicscore-web.service; ss -lntp "( sport = :8001 )"; nstat -az | grep -E "ListenOverflows|ListenDrops"'
```

From the clean worktree, stage only the isolated guard installer and execute
its **read-only** check followed by apply if successful:

```bash
git archive HEAD deploy/install_magicscore_nginx_guard.py deploy/nginx | ssh root@173.212.235.213 'GUARD_DIR=$(mktemp -d /tmp/magicscore-guard-XXXXXX) && tar -xf - -C "$GUARD_DIR" && python3 "$GUARD_DIR/deploy/install_magicscore_nginx_guard.py" && python3 "$GUARD_DIR/deploy/install_magicscore_nginx_guard.py" --apply'
```

An unexpected upstream layout or pre-existing limit rule deliberately stops the
installer; inspect only the relevant active server/limit declarations from
`nginx -T`, preserve existing policies and revise the plan. Do not paste the
whole config with credentials or alter Gunicorn workers blindly. Save the
printed backup path. Check `systemctl is-active nginx magicscore-web.service`
and use sequential GETs (no flood test against production).

## 3. After reviewed merge to main and passing exact-SHA gate

Fetch main and confirm the intended changes are in its SHA. Test the merged
SHA using a clean worktree if it differs from the gate SHA. Using this clean
merged release worktree (not the collector checkout):

```bash
SHA=$(git rev-parse HEAD)
git archive --format=tar.gz --output="/tmp/magicscore-${SHA}.tar.gz" "$SHA"
du -h "/tmp/magicscore-${SHA}.tar.gz"
scp "/tmp/magicscore-${SHA}.tar.gz" root@173.212.235.213:/tmp/
ssh root@173.212.235.213 "/opt/magicscore/bin/deploy_magicscore.sh $SHA /tmp/magicscore-$SHA.tar.gz"
```

Existing deployer enforces a 50 MB slim tracked archive, DB backup,
Django checks, compiled translations, static collect, atomic release pointer,
and rollback on public smoke failure. Stop if current runtime differs from
the expected release baseline. No overlay and no database migration added.

## 4. Generate and verify focus snapshot after successful release

```bash
ssh root@173.212.235.213 'systemctl start magicscore-sitemap-snapshot.service && journalctl -u magicscore-sitemap-snapshot.service -n 15 --no-pager'
python3 scripts/magicscore_seo_http_gate.py --require-focus --tournament-id 152
```

If the index is cached, allow 1 hour or purge only the precise affected
sitemap URL in Cloudflare, then repeat. If Cloudflare challenges a dated
public URL, verify the filtered page locally with the correct Host header
before changing the existing WAF rule. Optional public filter probe:
`--calendar-date 2026-12-02` (one GET). Verify browser calendar including
timezone, favorites, mobile, clean tournament, match and player.

Follow-up: compare **increments**, not cumulative counts, for listen overflow
and drops; monitor Gunicorn queue and Nginx 429/504 over real traffic. If 429
continues for real users with low worker load, review concurrency/rate and
adjust conservatively. Do not wait for a synthetic overload test on live site.
Check Search Console host status, inspect clean/faceted URLs, then submit the
new focus child maps and monitor counts and impressions in 7, 14 and 28 days.
