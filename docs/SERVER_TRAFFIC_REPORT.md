# Magicscore · server traffic report (read-only)

This one-off operator report is independent from GA4, the Django app, the provider
collectors, external APIs, and quota ledgers. It does not modify production,
install services or write databases. It reads **Nginx combined-format** origin
access logs (also `.gz` rotations) and prints only aggregate counts.

## Usage on the VPS

After the script is present on the VPS (a GitHub commit alone does **not**
install it), from the release/worktree containing this script:

```bash
sudo python3 scripts/magicscore_traffic_report.py \
  --log '/var/log/nginx/access.log*' \
  --from 2026-10-01 --to 2026-10-22 --tz Europe/Kyiv
```

The log path is **an example**; confirm the real `access_log` setting and
read permissions first. The script never changes Nginx configuration. The
requested range may exceed the available log retention; check the printed
`Observed log dates`. For machine-readable aggregate output use `--json`.
Do not publicly share raw logs: they can contain IP addresses and sensitive URLs.

Tests (no network, no Django):

```bash
python3 -m unittest discover -s tests -p 'test_magicscore_traffic_report.py' -v
```

## Interpretation

- Counted: HTTP `GET 200` on allowlisted public HTML routes defined in
  `web/urls.py` at implementation time; no API, login, callbacks, private
  reset URLs, static assets, bots with recognisable user agents, or redirects.
- `page_views`: count of matching Nginx access-log lines, **not** browser
  render confirmation. Reported search page views require an HTTP Referer header.
- `estimated_unique_visitors`: unique IP + user-agent combinations for the
  period, fingerprinted only in volatile process memory with a fresh secret;
  **not** a reliable count of individuals. Sessions use a 30-minute gap.
  No identity hashes, cookies, raw IPs, or user agents appear in the output.
- Behind Cloudflare, the origin may not see cached requests, and IP fields
  might be shared Cloudflare proxy IPs unless the origin is correctly configured
  to accept authenticated Cloudflare client IP headers. Verify before trusting
  visitor/session estimates. Never trust arbitrary client-provided IP headers.
- Bot filtering based on user agent is imperfect; automated browser clients
  may look human.
- Search Console clicks, GA4 users and Nginx page views are distinct measures.
  Align reporting timezones and compare **trends**, not direct equality.
- If routes change, update the public-route allowlist and tests.

No scheduled job is installed by this PR. This report is intended for one
bounded investigation before deciding whether a dashboard is actually useful.
