#!/usr/bin/env bash
set -euo pipefail

PROJECT=/data/projects/football_predictor
cd "$PROJECT"

source "$PROJECT/scripts/api_football_quota_policy.sh"
export API_FOOTBALL_QUOTA_CONSUMER=match_center
# MAGICSCORE: permanent append-only API-Football HTTP capture
export MAGICSCORE_P36_MAIN_HTTP_ARCHIVE=1
export MAGICSCORE_P36_HTTP_OBSERVER=1

test -n "${API_FOOTBALL_QUOTA_LEDGER:-}"
test -n "${API_FOOTBALL_QUOTA_BUDGETS:-}"

# Recover a stale provider-header anomaly only after verified API-Football
# /status. Fail closed on invalid status; this does not debit paid quota.
if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/api_football_quota_reconcile.py"; then
    echo "WARNING: provider quota reconciliation failed" >&2
fi

# A configured 75k/10k allocation MUST have authenticated /status proof
# for this UTC day. The ledger is never increased by a local assumption.
"$PROJECT/.venv/bin/python" -B - <<'PYQUOTA'
import os
from datetime import datetime, timezone
from data_collector.api_football.quota import DailyQuota
quota = DailyQuota.from_environment()
if quota is None or quota.consumer != "match_center":
    raise SystemExit("SAFETY STOP: missing shared Match Center quota")
with quota.state() as state:
    if quota.daily_limit == 75000 and not (
        state.get("confirmed_api_limit") == 75000
        and state.get("quota_status_baselined_day") == datetime.now(timezone.utc).date().isoformat()
    ):
        raise SystemExit("SAFETY STOP: 75k entitlement not verified by API-Football /status")
    print("MATCH CENTER QUOTA:", quota.limits["match_center"], "daily provider:", quota.daily_limit)
PYQUOTA

# Preserve the provider collection process exit status (pipefail).
# Stream stdout while collecting only the completion markers for fast push.
XI_LOG="$(mktemp /tmp/magicscore-prematch-xi.XXXXXXXX.log)"
trap 'rm -f "$XI_LOG"' EXIT

"$PROJECT/.venv/bin/python" manage.py sync_magicscore_match_center \
    --live-all \
    --commit \
    --past-minutes 240 \
    --future-minutes 90 \
    --max-fixtures 20 \
    --max-requests 24 \
    --request-interval 0.25 \
    --daily-reserve 500 \
    --live-interval-seconds 90 \
    --overdue-interval-seconds 120 \
    --upcoming-interval-seconds 900 | tee "$XI_LOG"

# Confirmed XIs go to the existing product importer immediately, instead
# of waiting for a periodic full sync. One already-existing serialized inbox,
# no separate API requests, no changes to the production code.
XI_IDS="$(sed -nE 's/^PREMATCH XI: match=([0-9]+) .*complete=1$/\1/p' "$XI_LOG" | sort -u | paste -sd, -)"
XI_PENDING="$PROJECT/logs/magicscore_prematch_xi_pending.txt"
mkdir -p "$PROJECT/logs"
if [[ -s "$XI_PENDING" ]]; then
    OLD_PENDING="$(cat "$XI_PENDING")"
    if [[ ! "$OLD_PENDING" =~ ^[0-9]+(,[0-9]+)*$ ]]; then
        echo "SAFETY STOP: malformed pending XI match IDs" >&2
        exit 1
    fi
    XI_IDS="${XI_IDS:+$XI_IDS,}$OLD_PENDING"
fi

if [[ -n "$XI_IDS" ]]; then
    XI_IDS="$(tr ',' '\n' <<< "$XI_IDS" | sort -un | paste -sd, -)"
    PENDING_TMP="$(mktemp "$PROJECT/logs/.prematch-xi.XXXXXXXX")"
    printf '%s\n' "$XI_IDS" > "$PENDING_TMP"
    mv -f "$PENDING_TMP" "$XI_PENDING"

    PUSH_LOG="$(mktemp /tmp/magicscore-prematch-push.XXXXXXXX.log)"
    trap 'rm -f "$XI_LOG" "$PUSH_LOG"' EXIT
    echo "PREMATCH XI FAST PUSH: matches=$XI_IDS"
    if MAGICSCORE_LIVE_DELTA_MATCH_IDS="$XI_IDS" \
        bash "$PROJECT/scripts/magicscore_live_delta_push.sh" | tee "$PUSH_LOG" \
        && grep -Eq '^LIVE DELTA: imported [1-9][0-9]* matches$' "$PUSH_LOG"; then
        # Clear only after the importer was actually started successfully.
        rm -f "$XI_PENDING"
    else
        echo "WARNING: prematch XI pending; next Match Center cycle retries" >&2
    fi
fi

# Independent Promiedos fixture board: conservative quota and consent gate.
# Runs only when MAGICSCORE_PROMIEDOS_LIVE_ENABLED=1, provider is enabled,
# canonical match windows are active and its 48-per-UTC-day cap allows a poll.
# Never consumes the protected API-Football shared ledger.
if [[ "${MAGICSCORE_PROMIEDOS_LIVE_ENABLED:-0}" == "1" ]]; then
    if ! "$PROJECT/.venv/bin/python" -B manage.py collect_promiedos_live_safe --collect; then
        echo "WARNING: permitted Promiedos LIVE cycle deferred" >&2
    fi
    # Promote only repeatably exact fixture identity from independent RAW.
    # Zero HTTP; no fuzzy promotion or unverified source use.
    if ! "$PROJECT/.venv/bin/python" -B manage.py verify_promiedos_live_identity --apply; then
        echo "WARNING: Promiedos exact identity verification deferred" >&2
    fi
fi

# BSD VERIFIED LIVE gap fill: one shared BSD lock and daily budget.
# Full API responses remain immutable RAW, including extended stat fields.
# Absence of strictly verified BSD LIVE links costs no provider HTTP.
if [[ "${MAGICSCORE_BSD_LIVE_ENABLED:-1}" == "1" ]]; then
    if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_bsd_enrichment_safe.py" --live; then
        echo "WARNING: BSD verified LIVE collector deferred" >&2
    fi
    if ! "$PROJECT/.venv/bin/python" -B manage.py normalize_bsd_football_details --apply --limit 40 --recent-hours 2; then
        echo "WARNING: BSD typed RAW normalization deferred" >&2
    fi
fi

# Independent verified Gamecenter details are projected from archived RAW.
# This command is entirely offline and retains explicit provider provenance.
if ! "$PROJECT/.venv/bin/python" -B manage.py project_promiedos_match_statistics --apply; then
    echo "WARNING: independent match statistics projection deferred" >&2
fi

# Generic normalized independent sources (GOAL, J.League and future
# verified providers) are delivered without provider HTTP or quota use.
if ! "$PROJECT/.venv/bin/python" -B manage.py project_verified_multisource_details --apply; then
    echo "WARNING: verified multisource details projection deferred" >&2
fi

# MAGICSCORE: independent LIVE scoreboard rescue from existing RAW only.
# Verified provider fixture IDs and fresh, non-regressing scores are required.
# Zero additional HTTP requests or changes to provider quota allocations.
if ! "$PROJECT/.venv/bin/python" -B manage.py sync_verified_provider_live_scores --apply; then
    echo "WARNING: verified independent LIVE score rescue deferred" >&2
fi

# MAGICSCORE: quota-bounded direct endpoint gap-fill (max 1 HTTP per cycle)
if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_api_football_gapfill.py" --collect; then
    echo "WARNING: noncritical API-Football gap-fill deferred" >&2
fi

# MAGICSCORE: link original HTTP receipts to canonical match IDs
if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_link_api_football_receipts.py" --days 2 --apply; then
    echo "WARNING: receipt linking deferred; live match collection succeeded" >&2
fi
 "$PUSH_LOG"; then
        # Clear only after the importer was actually started successfully.
        rm -f "$XI_PENDING"
    else
        echo "WARNING: prematch XI pending; next Match Center cycle retries" >&2
    fi
fi

# Independent Promiedos fixture board: conservative quota and consent gate.
# Runs only when MAGICSCORE_PROMIEDOS_LIVE_ENABLED=1, provider is enabled,
# canonical match windows are active and its 48-per-UTC-day cap allows a poll.
# Never consumes the protected API-Football shared ledger.
if [[ "${MAGICSCORE_PROMIEDOS_LIVE_ENABLED:-0}" == "1" ]]; then
    if ! "$PROJECT/.venv/bin/python" -B manage.py collect_promiedos_live_safe --collect; then
        echo "WARNING: permitted Promiedos LIVE cycle deferred" >&2
    fi
    # Promote only repeatably exact fixture identity from independent RAW.
    # Zero HTTP; no fuzzy promotion or unverified source use.
    if ! "$PROJECT/.venv/bin/python" -B manage.py verify_promiedos_live_identity --apply; then
        echo "WARNING: Promiedos exact identity verification deferred" >&2
    fi
fi

# BSD VERIFIED LIVE gap fill: one shared BSD lock and daily budget.
# Full API responses remain immutable RAW, including extended stat fields.
# Absence of strictly verified BSD LIVE links costs no provider HTTP.
if [[ "${MAGICSCORE_BSD_LIVE_ENABLED:-1}" == "1" ]]; then
    if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_bsd_enrichment_safe.py" --live; then
        echo "WARNING: BSD verified LIVE collector deferred" >&2
    fi
    if ! "$PROJECT/.venv/bin/python" -B manage.py normalize_bsd_football_details --apply --limit 40 --recent-hours 2; then
        echo "WARNING: BSD typed RAW normalization deferred" >&2
    fi
fi

# Independent verified Gamecenter details are projected from archived RAW.
# This command is entirely offline and retains explicit provider provenance.
if ! "$PROJECT/.venv/bin/python" -B manage.py project_promiedos_match_statistics --apply; then
    echo "WARNING: independent match statistics projection deferred" >&2
fi

# Generic normalized independent sources (GOAL, J.League and future
# verified providers) are delivered without provider HTTP or quota use.
if ! "$PROJECT/.venv/bin/python" -B manage.py project_verified_multisource_details --apply; then
    echo "WARNING: verified multisource details projection deferred" >&2
fi

# MAGICSCORE: independent LIVE scoreboard rescue from existing RAW only.
# Verified provider fixture IDs and fresh, non-regressing scores are required.
# Zero additional HTTP requests or changes to provider quota allocations.
if ! "$PROJECT/.venv/bin/python" -B manage.py sync_verified_provider_live_scores --apply; then
    echo "WARNING: verified independent LIVE score rescue deferred" >&2
fi

# MAGICSCORE: quota-bounded direct endpoint gap-fill (max 1 HTTP per cycle)
if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_api_football_gapfill.py" --collect; then
    echo "WARNING: noncritical API-Football gap-fill deferred" >&2
fi

# MAGICSCORE: link original HTTP receipts to canonical match IDs
if ! "$PROJECT/.venv/bin/python" -B "$PROJECT/scripts/magicscore_link_api_football_receipts.py" --days 2 --apply; then
    echo "WARNING: receipt linking deferred; live match collection succeeded" >&2
fi
