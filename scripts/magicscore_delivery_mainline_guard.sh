#!/usr/bin/env bash
# Shared, fail-closed Git ancestry guard for scheduled delivery.
# Allows a local main behind origin/main ONLY if delivery dependencies are
# unchanged across that forward-only history. Never updates the checkout.
magicscore_require_mainline_for_paths() {
    local wt="$1" label="$2"
    shift 2
    local -a protected_paths=("$@")
    local changed

    if [[ "${#protected_paths[@]}" -eq 0 ]]; then
        echo "$label BLOCKED: empty protected path set" >&2
        return 1
    fi
    if [[ "$(git -C "$wt" branch --show-current)" != main ]]; then
        echo "$label BLOCKED: checkout is not local main" >&2
        return 1
    fi
    if ! git -C "$wt" rev-parse --verify origin/main >/dev/null 2>&1; then
        echo "$label BLOCKED: origin/main is unavailable" >&2
        return 1
    fi
    if git -C "$wt" merge-base --is-ancestor origin/main HEAD; then
        return 0
    fi
    if git -C "$wt" merge-base --is-ancestor HEAD origin/main; then
        if ! changed="$(git -C "$wt" diff --name-only HEAD origin/main -- "${protected_paths[@]}")"; then
            echo "$label BLOCKED: cannot compare protected dependencies" >&2
            return 1
        fi
        if [[ -n "$changed" ]]; then
            printf '%s BLOCKED: remote main changed delivery dependencies:\n%s\n' "$label" "$changed" >&2
            return 1
        fi
        echo "$label: local main behind origin/main; protected delivery dependencies unchanged"
        return 0
    fi
    echo "$label BLOCKED: local main and origin/main diverged" >&2
    return 1
}
