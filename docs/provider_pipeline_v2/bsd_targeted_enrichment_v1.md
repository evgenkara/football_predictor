# BSD targeted enrichment v1

This lane is independent, RAW-only, append-only and dry-run by default. It
does not import Django models and does not write PostgreSQL or product tables.
It reuses the endpoint contract from the BSD adapter and the classification
semantics from the global enrichment and quota-backfill collectors.

## Offline selection and planning

The candidate exporter is the only database-aware component. It forces the
PostgreSQL session read-only, requires safe settled BSD links, freezes both
provider IDs, and records concrete API-Football gaps. It exports compact
metadata only; RAW response bodies remain in their existing store.

    /data/projects/football_predictor/.venv/bin/python \
      scripts/provider_research/export_bsd_targeted_candidates.py \
      --env-file /data/projects/football_predictor/.env \
      --output /tmp/bsd_targeted_source.json \
      --raw-output-root /data/staging/magicscore_bsd_targeted_enrichment_v1 \
      --limit 24 --scan-limit 24

    python scripts/provider_research/bsd_targeted_enrichment.py \
      --source /tmp/bsd_targeted_source.json \
      --output-root /data/staging/magicscore_bsd_targeted_enrichment_v1

The first run freezes candidate_manifest.json; later attempts to replace it
with different content fail. The request plan always records an explicit
decision for statistics, lineups, player statistics and incidents. Existing
responses are reused even when empty, preventing needless quota spend.

## HTTP gate (not approved)

Do not create a quota confirmation or pass the execution flags until an
operator explicitly approves real HTTP. A confirmation must be outside the
repository and contain:

    {
      "provider": "bsd_football",
      "utc_date": "YYYY-MM-DD",
      "account_limit": 0,
      "confirmed_remaining": 0,
      "expires_at": "YYYY-MM-DDT00:00:00Z",
      "staging_daily_allowance": 4,
      "cross_process_ledger": "/data/staging/magicscore_provider_autonomous_v1/audit/request_ledger.ndjson",
      "coordinated_producers": [
        "autonomous_provider_staging_v1",
        "bsd_targeted_enrichment_v1"
      ],
      "evidence": "operator-reviewed provider dashboard or signed contract"
    }

Placeholder zero values intentionally fail closed. On an approved invocation,
the targeted collector takes the existing campaign's .scheduler.lock,
rechecks same-day reservations, appends a reservation to the shared request
ledger, and performs only the first deduplicated task. This makes a crash
conservative: the reserved request still consumes one of the four staging
slots. The response body and sanitized metadata are written only below the
independent targeted output root.

Do not install or enable a service or timer for this lane. The running campaign
checkpoint and all production collectors, GOAL, OddsPapi, PropLine/The Odds API
P2, and existing timers remain untouched.
