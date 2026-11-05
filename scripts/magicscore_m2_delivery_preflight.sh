#!/usr/bin/env bash
# Shared policy for one M2 provider-native delivery checkout.
# Sourced by the delivery script; no network, DB, cursor or VPS writes.

M2_DELIVERY_CRITICAL_PATHS=(
    manage.py
    config
    provider_data
    predictions/models.py
    predictions/migrations
    predictions/services/product_sync.py
    predictions/management/commands/export_magicscore_provider_delta.py
    scripts/magicscore_m2_fair_provider_push.sh
    scripts/magicscore_m2_delivery_preflight.sh
    scripts/control_delivery_ack.sh
)

m2_delivery_preflight() {
    local wt="$1"
    local changes dirty unrelated
    if [[ "$(git -C "$wt" branch --show-current)" != main ]]; then
        echo "M2 FAIR BLOCKED: runtime checkout is not main" >&2
        return 1
    fi
    if ! git -C "$wt" rev-parse --verify origin/main >/dev/null 2>&1; then
        echo "M2 FAIR BLOCKED: missing origin/main ref" >&2
        return 1
    fi
    if git -C "$wt" merge-base --is-ancestor origin/main HEAD; then
        : # local main includes the fetched remote main
    elif git -C "$wt" merge-base --is-ancestor HEAD origin/main; then
        changes="$(git -C "$wt" diff --name-only HEAD origin/main -- "${M2_DELIVERY_CRITICAL_PATHS[@]}")"
        if [[ -n "$changes" ]]; then
            printf 'M2 FAIR BLOCKED: updated delivery dependencies require checkout update:\n%s\n' "$changes" >&2
            return 1
        fi
        echo "M2 FAIR: local main behind origin/main; delivery dependencies unchanged"
    else
        echo "M2 FAIR BLOCKED: local main and origin/main diverged" >&2
        return 1
    fi
    dirty="$(git -C "$wt" status --porcelain --untracked-files=no -- "${M2_DELIVERY_CRITICAL_PATHS[@]}")"
    if [[ -n "$dirty" ]]; then
        printf 'M2 FAIR BLOCKED: local delivery dependencies modified:\n%s\n' "$dirty" >&2
        return 1
    fi
    unrelated="$(git -C "$wt" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**')"
    if [[ -n "$unrelated" ]]; then
        echo "M2 FAIR: unrelated tracked edits present; critical dependencies clean"
    fi
    echo "M2 FAIR: delivery code preflight OK"
}
