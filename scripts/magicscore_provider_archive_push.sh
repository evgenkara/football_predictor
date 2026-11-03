#!/usr/bin/env bash
# Incrementally ship complete native provider JSON via EXISTING Product Sync
# transport and the EXISTING magicscore-product-import.service on VPS.
# No external provider HTTP, no extra remote SSH privileges. Disabled by default.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT="${MAGICSCORE_PROVIDER_DELIVERY_WT:-$BASE}"
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE=/var/lib/magicscore-sync/inbox/product.json.gz
LOCK=/tmp/magicscore-product-sync.lock
source "$BASE/scripts/control_delivery_ack.sh"
CURSOR_FILE="$BASE/artifacts/provider_product_delivery/v1.cursor"

if [[ "${MAGICSCORE_PROVIDER_DELIVERY_V1:-0}" != 1 ]]; then
    echo "PROVIDER DELIVERY: disabled until schema-v6 VPS importer is installed"
    exit 0
fi

# Report precise preflight failures. A silent exit 1 here previously made
# the ten-minute timer look healthy while no player careers reached the VPS.
[[ -x "$PY" ]] || { echo "PROVIDER DELIVERY BLOCKED: missing Python venv" >&2; exit 1; }
[[ -r "$KEY" ]] || { echo "PROVIDER DELIVERY BLOCKED: unreadable SSH identity" >&2; exit 1; }
[[ -f "$WT/.env" ]] || { echo "PROVIDER DELIVERY BLOCKED: missing checkout .env" >&2; exit 1; }
# Only files used by this delivery process can affect source-to-VPS
# integrity. Local odds collector edits must not disable player delivery.
# The provider_data package includes models, exporters and publication policy.
DELIVERY_CRITICAL_PATHS=(
    manage.py
    config
    provider_data
    predictions/services/product_sync.py
    predictions/management/commands/export_magicscore_provider_delta.py
    scripts/magicscore_provider_archive_push.sh
    scripts/control_delivery_ack.sh
)
# A caller may still pin an exact SHA for an explicitly approved replay.
EXPECTED_SHA="${MAGICSCORE_PROVIDER_DELIVERY_SHA:-}"
if [[ -n "$EXPECTED_SHA" ]]; then
    [[ "$EXPECTED_SHA" =~ ^[0-9a-f]{40}$ ]] || {
        echo "PROVIDER DELIVERY BLOCKED: invalid pinned SHA" >&2; exit 1;
    }
    [[ "$(git -C "$WT" rev-parse HEAD)" == "$EXPECTED_SHA" ]] || {
        echo "PROVIDER DELIVERY BLOCKED: pinned checkout SHA mismatch" >&2
        exit 1
    }
else
    [[ "$(git -C "$WT" branch --show-current)" == main ]] || {
        echo "PROVIDER DELIVERY BLOCKED: runtime checkout is not main" >&2
        exit 1
    }
    git -C "$WT" rev-parse --verify origin/main >/dev/null 2>&1 || {
        echo "PROVIDER DELIVERY BLOCKED: missing origin/main ref" >&2
        exit 1
    }
    if git -C "$WT" merge-base --is-ancestor origin/main HEAD; then
        : # Runtime main is at or ahead of the tracked remote.
    elif git -C "$WT" merge-base --is-ancestor HEAD origin/main; then
        # Other teams deploy unrelated homepage/SEO/payment commits to main.
        # A clean, previously reviewed main checkout must not lose career
        # delivery merely because another service fetched those new commits.
        # Fail closed if the delivery pipeline or its database contract changed.
        delivery_changes="$(git -C "$WT" diff --name-only HEAD origin/main -- \
            "${DELIVERY_CRITICAL_PATHS[@]}")"
        if [[ -n "$delivery_changes" ]]; then
            printf 'PROVIDER DELIVERY BLOCKED: updated delivery files require checkout update:\n%s\n' "$delivery_changes" >&2
            exit 1
        fi
        echo "PROVIDER DELIVERY: clean main behind origin/main; delivery files unchanged, continuing"
    else
        echo "PROVIDER DELIVERY BLOCKED: main and origin/main diverged" >&2
        exit 1
    fi
fi
# Scope dirty-tree protection to the code that executes this delivery.
# Work in other parts of main (e.g. an odds collector memory fix) is safe to
# leave intact and does not authorize changing any provider-delivery code.
delivery_dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- \
    "${DELIVERY_CRITICAL_PATHS[@]}")"
if [[ -n "$delivery_dirty" ]]; then
    printf 'PROVIDER DELIVERY BLOCKED: local delivery dependencies modified:\n%s\n' "$delivery_dirty" >&2
    exit 1
fi
unrelated_dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**')"
if [[ -n "$unrelated_dirty" ]]; then
    echo "PROVIDER DELIVERY: unrelated tracked modifications present; protected delivery paths are clean"
fi

exec 9>"$LOCK"
if ! flock -n 9; then
    echo "PROVIDER DELIVERY: another product import owns the lock; retry next cycle"
    exit 0
fi

# One existing Product Sync lock, THREE independently acknowledged cursors.
# Prioritize player history without skipping old general archive data.
PLAYER_CURSOR_FILE="$BASE/artifacts/provider_product_delivery/player_priority_v1.cursor"
CAREER_CURSOR_FILE="$BASE/artifacts/provider_product_delivery/career_pre2025_v1.cursor"
# Explicit one-off catch-up for old source observations excluded by earlier
# exporter versions. Own ACK cursor; never rewind the live career lane.
CAREER_REPLAY="${MAGICSCORE_CAREER_PREOCT_REPLAY:-0}"
if [[ "$CAREER_REPLAY" == 1 ]]; then
    CAREER_CURSOR_FILE="$BASE/artifacts/provider_product_delivery/career_preoct_replay_v1.cursor"
elif [[ "$CAREER_REPLAY" != 0 ]]; then
    echo "Invalid career replay switch" >&2
    exit 2
fi
MAX_BATCHES="${MAGICSCORE_PROVIDER_DELIVERY_BATCHES_PER_RUN:-100}"
PLAYER_BATCHES="${MAGICSCORE_PLAYER_DELIVERY_BATCHES_PER_RUN:-8}"
CAREER_BATCHES="${MAGICSCORE_CAREER_DELIVERY_BATCHES_PER_RUN:-12}"
[[ "$MAX_BATCHES" =~ ^[1-9][0-9]*$ ]] && (( MAX_BATCHES <= 100 )) || exit 2
[[ "$PLAYER_BATCHES" =~ ^(0|[1-9][0-9]*)$ ]] && (( PLAYER_BATCHES <= 30 )) || exit 2
[[ "$CAREER_BATCHES" =~ ^(0|[1-9][0-9]*)$ ]] && (( CAREER_BATCHES <= 30 )) || exit 2
DEADLINE=$((SECONDS + 240))
# Keep the old player stream and general archive moving even while fast
# tracking old careers. One lock, 240s cap, no extra parallel imports.
CAREER_DEADLINE=$((SECONDS + 45))
PLAYER_DEADLINE=$((SECONDS + 120))
tmp="$(mktemp /tmp/magicscore-provider-product.XXXXXX.json.gz)"
trap 'rm -f "$tmp"' EXIT
cd "$WT"

deliver_stream() {
    local stream="$1"
    local stream_cursor_file="$CURSOR_FILE"
    local receipt_name="$stream"
    local stream_receipt_file="$BASE/artifacts/provider_product_delivery/${stream}_v1.receipt.json"
    local stream_max_batches="$MAX_BATCHES"
    local -a selector=()
    if [[ "$stream" == "player" ]]; then
        stream_cursor_file="$PLAYER_CURSOR_FILE"
        stream_max_batches="$PLAYER_BATCHES"
        selector=(--player-only)
    elif [[ "$stream" == "career" ]]; then
        stream_cursor_file="$CAREER_CURSOR_FILE"
        stream_max_batches="$CAREER_BATCHES"
        selector=(--career-only)
        if [[ "$CAREER_REPLAY" == 1 ]]; then
            receipt_name="career_replay"
            stream_receipt_file="$BASE/artifacts/provider_product_delivery/career_preoct_replay_v1.receipt.json"
        fi
    fi
cursor=0
if [[ -f "$stream_cursor_file" ]]; then
    cursor="$(cat "$stream_cursor_file")"
fi
[[ "$cursor" =~ ^(0|[1-9][0-9]*)$ ]] || {
    echo "PROVIDER DELIVERY: invalid cursor file" >&2
    exit 1
}

# A single 300-row package every ten minutes cannot catch up with the
# already accumulated source observations. Drain up to 100 SMALL packages
# under the SAME Product Sync lock, with a strict 240-second deadline.
# No extra provider API requests are made.


mkdir -p "$(dirname "$stream_cursor_file")"
start_cursor="$cursor"
committed=0

for ((batch=1; batch<=stream_max_batches; batch++)); do
    if [[ "$stream" == "career" ]] && (( SECONDS >= CAREER_DEADLINE )); then
        echo "CAREER DELIVERY: 45s priority share reached"
        break
    fi
    if [[ "$stream" == "player" ]] && (( SECONDS >= PLAYER_DEADLINE )); then
        echo "PLAYER DELIVERY: 75s priority share reached"
        break
    fi
    if (( SECONDS >= DEADLINE )); then
        echo "PROVIDER DELIVERY: stopping at 240s safety window"
        break
    fi

    "$PY" -B manage.py export_magicscore_provider_delta \
        --output "$tmp" --after-id "$cursor" "${selector[@]}"

    # Validate the exported cursor before transporting; this does NOT commit it.
    validation="$("$PY" - "$tmp" "$cursor" "$stream" <<'PY'
import gzip
import json
import sys

with gzip.open(sys.argv[1], "rt", encoding="utf-8") as stream:
    payload = json.load(stream)
assert payload["schema_version"] == 6
assert payload["kind"] == "provider_archive_delta_v1"
assert set(payload["sections"]) == {"provider_data.ProductEntity"}
page = payload["sections"]["provider_data.ProductEntity"]
assert page["after_id"] == int(sys.argv[2])
assert isinstance(page["through_id"], int)
assert page["through_id"] >= page["after_id"]
assert len(page["rows"]) <= 300
skipped = page.get("skipped_count", 0)
assert type(skipped) is int and 0 <= skipped <= 300
assert len(page["rows"]) + skipped <= 300
if page["rows"]:
    assert page["through_id"] > page["after_id"]
    assert page["rows"][-1]["source_observation_id"] <= page["through_id"]
    if skipped == 0:
        assert page["rows"][-1]["source_observation_id"] == page["through_id"]
elif skipped:
    # An all-historical page carries no JSON but must still get a
    # successful remote acknowledgement before the local cursor advances.
    assert page["through_id"] > page["after_id"]
else:
    assert page["through_id"] == page["after_id"]
if sys.argv[3] == "career":
    assert all(
        row["provider_slug"] == "api_football"
        and (
            row["entity_type"] == "player_team_history"
            and row["source_endpoint"] == "/players/teams"
            or row["entity_type"] == "player"
            and row["source_endpoint"] == "/players"
            or row["entity_type"] == "team"
            and row["source_endpoint"] == "/teams"
        )
        for row in page["rows"]
    )
if sys.argv[3] == "player":
    assert all(
        row["provider_slug"] == "api_football"
        and (
            row["entity_type"] in (
                "player", "player_team_history", "transfer_history",
                "injury", "sidelined", "player_trophies",
            )
            or (
                row["entity_type"] == "team"
                and row["source_endpoint"] == "/teams"
            )
        )
        for row in page["rows"]
    )
print(page["through_id"])
print(len(page["rows"]))
PY
)"
    next="$(sed -n '1p' <<<"$validation")"
    batch_objects="$(sed -n '2p' <<<"$validation")"
    [[ "$next" =~ ^(0|[1-9][0-9]*)$ && "$batch_objects" =~ ^(0|[1-9][0-9]*)$ ]] || {
        echo "PROVIDER DELIVERY: invalid bounded export metrics" >&2
        exit 1
    }

    if [[ "$next" == "$cursor" ]]; then
        echo "PROVIDER DELIVERY: $stream caught up at cursor=$cursor"
        break
    fi

    rsync -az --chmod=F640 \
        -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
        "$tmp" "magicsync@$HOST:$REMOTE"

    # Each remote import MUST emit this invocation's schema-v6 ACK before the
    # next batch and before the independently owned local cursor can move.
    IMPORT_LOG="$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
        "magicsync@$HOST" \
        'before=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log 2>/dev/null || echo missing); before_sig=$(printf %s "$before" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1); started=$(/usr/bin/date +%s); sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && after=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log) && after_sig=$(printf %s "$after" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1) && log_mtime=$(/usr/bin/stat -c %Y /var/lib/magicscore-product-import/last-run.log) && echo "CONTROL_REMOTE_LOG started=$started mtime=$log_mtime before=$before_sig after=$after_sig" && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')"
    magicscore_verify_remote_ack "$IMPORT_LOG" \
        'PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success' || {
        echo "PROVIDER DELIVERY: missing current-invocation schema-v6 ACK; cursor unchanged" >&2
        exit 1
    }

    pointer="$(mktemp "${stream_cursor_file}.XXXXXX")"
    printf '%s\n' "$next" > "$pointer"
    chmod 600 "$pointer"
    mv -f "$pointer" "$stream_cursor_file"
    cursor="$next"
    "$PY" - "$tmp" "$stream_receipt_file" "$receipt_name" "$cursor" "$batch_objects" <<'PY'
import hashlib, json, os, sys, tempfile, uuid
from datetime import datetime, timezone

source, target, name, cursor, objects = sys.argv[1:]
cursor, objects = int(cursor), int(objects)
previous_total = 0
try:
    with open(target, encoding="utf-8") as stream:
        previous = json.load(stream)
    if previous.get("version") == 1 and previous.get("name") == name:
        previous_total = int(previous["records_acked_total"])
        if previous_total < 0: previous_total = 0
except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
    pass
with open(source, "rb") as stream:
    source_sha = hashlib.sha256(stream.read()).hexdigest()
now = datetime.now(timezone.utc).isoformat()
receipt = {
    "version": 1, "name": name,
    "last_success_at": now, "received_at": now,
    "schema": 6, "kind": "provider_archive_delta_v1",
    "run_id": str(uuid.uuid4()), "source_sha": source_sha,
    "objects": objects, "cursor": cursor,
    "records_acked_total": previous_total + objects,
}
fd, temporary = tempfile.mkstemp(prefix=os.path.basename(target) + ".", dir=os.path.dirname(target))
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(receipt, stream, sort_keys=True, separators=(",", ":"))
        stream.write("\n")
        stream.flush(); os.fsync(stream.fileno())
    os.chmod(temporary, 0o600)
    os.replace(temporary, target)
finally:
    if os.path.exists(temporary): os.unlink(temporary)
PY
    committed=$((committed + 1))
    echo "PROVIDER DELIVERY: $stream batch=$batch committed cursor=$cursor"
done

echo "PROVIDER DELIVERY: $stream $committed batch(es); cursor $start_cursor -> $cursor"

}

# Old seasons have a tiny dedicated cursor: no waiting behind unrelated
# player cards, matches or years of raw receipts. ACK before cursor commit.
if (( CAREER_BATCHES > 0 )); then
    deliver_stream career
fi
# Replay is manually enabled only in a pinned, validated code checkout.
# Do not spend its run window on unrelated player/archive cursors.
if [[ "$CAREER_REPLAY" == 1 ]]; then
    echo "CAREER PREOCT REPLAY: separate ACK cursor; general lanes untouched"
    exit 0
fi
# General player and archive streams remain monotonic and independent.
if (( PLAYER_BATCHES > 0 )); then
    deliver_stream player
fi
deliver_stream archive
