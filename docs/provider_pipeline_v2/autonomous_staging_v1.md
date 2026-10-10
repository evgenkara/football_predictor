# Autonomous Provider Collection v1

This is a bounded 72-hour staging campaign. It does not install or enable any
timer, write to production PostgreSQL, invoke a production collector, or admit
canonical identity. The scheduler is a one-shot process; systemd supplies the
hourly wake-up only after explicit operator approval.

## Provider routing

| Provider | Route | Interval | Per-run / daily HTTP cap |
|---|---|---:|---:|
| API-Football | reuse production evidence | 1h | 0 |
| BSD Football | staging RAW | 6h | 1 / 4 |
| Promiedos | reuse production evidence | 4h | 0 |
| Saudi | reuse production evidence | 6h | 0 |
| Highlightly | staging targeted RAW | 6h | 1 / 4 |
| GOAL API | one canary after cutoff | once | 5 total |
| Украина ПФЛ | reuse production evidence | 1h | 0 |
| J.League SFMS02 | staging historical RAW | 12h | 1 / 2 |
| BETON/Altenar | reuse production evidence | 1h | 0 |
| OddsPapi | staging RAW canary | 24h | 5 total across the campaign |

Every exact request is deduplicated inside its interval bucket. The campaign
also enforces a filesystem lock, a ten-minute process deadline, eight requests
and 20 MiB of RAW per tick, provider daily budgets, one GiB minimum free space,
content hashes, append-only request/cycle ledgers and a hard campaign deadline.
An HTTP 401/403/429 is retained as evidence and is never retried by the tick.

GOAL uses the existing shared quota coordinator in production PostgreSQL. The
staging service connects as a dedicated role which can mutate only four quota
runtime tables; startup fails if that role has DML privileges on any other
table. The canary is refused before `2026-10-11T00:00:00Z`, while the
production timer is active, or when the quota manager fails closed. Its local
checkpoint caps the complete canary at five transport attempts, including the
quota probe. A successful canary writes `goal/targeted_collection_plan.json`
with a conservative proposal, but no regular GOAL plan is activated automatically.

## Acceptance and manual launch

Use a durable root owned only by the staging service account:

```bash
sudo install -d -o karabass -g karabass -m 0700 /data/staging/magicscore_provider_autonomous_v1

/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/autonomous_provider_staging.py \
  --config config/provider_staging_v1.json \
  --output-root /data/staging/magicscore_provider_autonomous_v1 \
  --preflight

/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/autonomous_provider_staging.py \
  --config config/provider_staging_v1.json \
  --output-root /data/staging/magicscore_provider_autonomous_v1 \
  --initialize --accepted-by OPERATOR_NAME
```

Review `preflight.json`, especially timer states and every BLOCKED reason. Then
installing and enabling the staging-only units is a separate operator action:

```bash
sudo install -m 0644 deploy/systemd/magicscore-provider-staging-v1.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/magicscore-provider-staging-v1.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now magicscore-provider-staging-v1.timer
```

The environment file named by the service must exist, may be empty, and must be
root-owned mode `0600`; it is not used to store provider secrets. Existing
provider credentials remain in the production dotenv, which is only parsed as
data and is never shell-sourced.

Check progress without changing state:

```bash
systemctl status magicscore-provider-staging-v1.timer
journalctl -u magicscore-provider-staging-v1.service --since today
python -m json.tool /data/staging/magicscore_provider_autonomous_v1/latest_cycle.json
python -m json.tool /data/staging/magicscore_provider_autonomous_v1/quality/latest.json
```

After the deadline, ticks return `CAMPAIGN_COMPLETE`. Disable the timer
manually; no production timer is ever modified:

```bash
sudo systemctl disable --now magicscore-provider-staging-v1.timer
```

## Data-quality semantics

The daily quality file reports RAW, normalized and production-admitted counts
separately. Staging-native responses always have `production_admitted=false`.
Canonical matched, ambiguous and independently verified counts stay zero until
an offline identity review supplies evidence; the scheduler never promotes
them. Consequently, incremental coverage over API-Football is also reported as
zero/not-computable rather than inferred from merely similar external IDs.

The J.League manifest contains only tournament IDs 96/87 (J2/J3) and the
collector CLI explicitly restricts league choices to J2/J3 and years
2023–2025. That is the direct cause of missing J1. The staging scheduler safely
continues the existing J2/J3 history one request at a time. J1 needs a separate
audited manifest before any request.

The PFL collector has six fixed current-season endpoints: calendars and
standings for First, Second A and Second B. None accepts a season parameter, so
older seasons cannot be claimed from this interface. The existing gated
production collector remains the only HTTP owner during this campaign.

OddsPapi's legacy `collect_oddspapi_fallback_shadow` was found in the production
tree, and `ODDSPAPI_API_KEY` is present in the production dotenv. For the UTC
day 2026-10-10 its cache proves 31 attempts (one fixture board and 30 batch
responses), implying at most 219 of the free 250 remain. That inference alone
does not authorize HTTP. `reconcile_oddspapi_quota` must match the artifact
count and receive operator-confirmed remaining/reset evidence. Until then the
shared ledger fails closed. The new collector requests only a fixture board,
writes RAW plus sanitized metadata under the staging root, never imports or
writes football/prediction identity models, never retries 429, and has a
persisted five-request campaign ceiling.

## Shared quota control-plane deployment

Apply only the provider-data migration and bootstrap rows with the normal
deployment identity. These commands do not start HTTP or timers:

```bash
cd /data/projects/football_predictor
.venv/bin/python manage.py migrate provider_data
.venv/bin/python manage.py bootstrap_goal_api
.venv/bin/python manage.py bootstrap_oddspapi_staging

sudo -u postgres createuser --pwprompt magicscore_provider_quota
sudo -u postgres psql -d football_predictor \
  --set=quota_role=magicscore_provider_quota \
  --set=quota_database=football_predictor \
  --file deploy/sql/provider_quota_runtime_role.sql
```

Put only the restricted database connection and guard values in the root-owned
`/etc/magicscore/provider-staging-v1.env`; provider API keys continue to be
read from the production dotenv as data and DB variables from that file are
not passed to child collectors:

```dotenv
DB_NAME=football_predictor
DB_USER=magicscore_provider_quota
DB_PASSWORD=<operator-supplied>
DB_HOST=127.0.0.1
DB_PORT=5432
PROVIDER_QUOTA_DB_ROLE=magicscore_provider_quota
```

Reconcile OddsPapi in dry-run mode first. The commit form is safe only after
the operator has verified the dashboard's remaining value and the next reset
is exactly midnight UTC:

```bash
.venv/bin/python manage.py reconcile_oddspapi_quota \
  cache/odds_sources/oddspapi/shadow \
  --date 2026-10-10 --expected-count 31 \
  --confirmed-remaining 219 --confirmed-reset 2026-10-11T00:00:00Z \
  --evidence 'provider dashboard checked by OPERATOR at TIMESTAMP'

# Repeat the reviewed command with --commit. Do not add --commit if the
# dashboard value/reset differs; investigate and use the lower confirmed value.
```

The existing campaign state directory is reused verbatim; never remove
`state/campaign.json`, provider checkpoints, or audit ledgers during deploy.
Install the service unit and run `--preflight`, but leave
`magicscore-provider-staging-v1.timer` disabled until explicit acceptance.
