#!/usr/bin/env bash
# Export versioned canonical product from the canonical local main checkout.
# Purpose: deliver newly registered PFL and API-Football club rosters to VPS.
# No provider HTTP; does not alter existing fast LIVE Delta or context timers.
set -Eeuo pipefail
umask 077
BASE=/data/projects/football_predictor
WT="$BASE"
PY="$BASE/.venv/bin/python"
KEY=/home/karabass/.ssh/magicscore_product_sync
HOST=173.212.235.213
REMOTE="/var/lib/magicscore-sync/inbox/product.json.gz"
LOCK=/tmp/magicscore-product-sync.lock
source "$BASE/scripts/control_delivery_ack.sh"
# Keep delivery off until the schema-v6 importer and 0009 migration are
# installed on VPS. Old schema-v5 importers reject extension payloads.
ARCHIVE_DELIVERY="${MAGICSCORE_PROVIDER_DELIVERY_V1:-0}"
PREMATCH_V7="${MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED:-0}"
case "$ARCHIVE_DELIVERY" in
    0|1) ;;
    *) echo "MAGICSCORE_PROVIDER_DELIVERY_V1 must be 0 or 1" >&2; exit 2 ;;
esac
case "$PREMATCH_V7" in
    0|1) ;;
    *) echo "MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED must be 0 or 1" >&2; exit 2 ;;
esac
if [[ "$ARCHIVE_DELIVERY" == 1 && "$PREMATCH_V7" == 1 ]]; then
    echo "Provider schema v6 and prematch schema v7 require separate Product Sync invocations" >&2
    exit 2
fi
export MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED="$PREMATCH_V7"
CURSOR_FILE="$BASE/artifacts/provider_product_delivery/v1.cursor"
FULL_RECEIPT_FILE="$BASE/artifacts/provider_product_delivery/full_product_sync_v1.receipt.json"
SEASONAL_CURSOR_FILE="$BASE/artifacts/season_calendar/publication.cursor"
SEASONAL_ENABLE_FILE="$BASE/artifacts/season_calendar/enable_publication"
SEASONAL_ARGS=()
ARCHIVE_ARGS=()
if [[ "$ARCHIVE_DELIVERY" == 1 ]]; then
    cursor=0
    if [[ -f "$CURSOR_FILE" ]]; then
        cursor="$(cat "$CURSOR_FILE")"
    fi
    [[ "$cursor" =~ ^(0|[1-9][0-9]*)$ ]] || {
        echo "Invalid provider delivery cursor" >&2
        exit 1
    }
    ARCHIVE_ARGS=(--archive-after-id "$cursor")
fi

[[ -x "$PY" ]] || { echo "FULL PRODUCT BLOCKED: Python interpreter unavailable at $PY" >&2; exit 1; }
[[ -r "$KEY" ]] || { echo "FULL PRODUCT BLOCKED: SSH identity unavailable at $KEY" >&2; exit 1; }
[[ -f "$WT/.env" ]] || { echo "FULL PRODUCT BLOCKED: project .env missing" >&2; exit 1; }
# Product export depends on these tracked Django/schema/exporter paths.
# Unrelated collector work (e.g. in-progress API-Football odds memory fixes)
# must not stop delivery of the existing canonical data to the VPS.
# The main/origin-main ancestry check above remains mandatory.
FULL_PRODUCT_CRITICAL_PATHS=(
    manage.py
    config
    api
    football
    web
    predictions
    provider_data
    chronicle
    data_collector/__init__.py
    data_collector/apps.py
    data_collector/models.py
    data_collector/migrations
    scripts/magicscore_full_product_from_delivery.sh
    scripts/control_delivery_ack.sh
    scripts/magicscore_delivery_mainline_guard.sh
)
# Allow remote-only Android/SEO commits while keeping schema/export code
# pinned. Refuse divergence or any changed protected path, with a reason.
source "$BASE/scripts/magicscore_delivery_mainline_guard.sh"
magicscore_require_mainline_for_paths "$WT" "FULL PRODUCT" "${FULL_PRODUCT_CRITICAL_PATHS[@]}"
product_dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- \
    "${FULL_PRODUCT_CRITICAL_PATHS[@]}")"
if [[ -n "$product_dirty" ]]; then
    printf 'FULL PRODUCT BLOCKED: local export/runtime dependencies modified:\n%s\n' "$product_dirty" >&2
    exit 1
fi
# Preserve visibility of unrelated dirty tracked files, without refusing to
# export. Mutable artifact cursors remain outside the protected source tree.
unrelated_dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**')"
if [[ -n "$unrelated_dirty" ]]; then
    echo "FULL PRODUCT: unrelated tracked edits present; export dependencies are clean"
fi

exec 9>"$LOCK"
if ! flock -w 90 9; then
    echo "FULL PRODUCT: busy, next scheduled cycle will retry"
    exit 1
fi

tmp="$(mktemp /tmp/magicscore-roster-product.XXXXXX.json.gz)"
export_log="$(mktemp /tmp/magicscore-seasonal-export.XXXXXX.log)"
trap 'rm -f "$tmp" "$export_log"' EXIT
# Only the existing schema-v5 full product owns the distant fixture cursor.
# The cursor is saved AFTER the remote importer confirms this exact payload.
seasonal_after=0
if [[ "$ARCHIVE_DELIVERY" == 0 && "$PREMATCH_V7" == 0 && -f "$SEASONAL_ENABLE_FILE" ]]; then
    if [[ -s "$SEASONAL_CURSOR_FILE" ]]; then
        seasonal_after="$(cat "$SEASONAL_CURSOR_FILE")"
    fi
    [[ "$seasonal_after" =~ ^(0|[1-9][0-9]*)$ ]] || {
        echo "FULL PRODUCT: invalid seasonal calendar cursor" >&2; exit 1;
    }
    SEASONAL_ARGS=(
        --seasonal-after-id "$seasonal_after"
        --seasonal-max-rows 2000 --seasonal-horizon-days 460
    )
fi
cd "$WT"
"$PY" -B manage.py export_magicscore_product \
    --output "$tmp" --past-days 3 --future-days 14 \
    --future-calendar-timezone Europe/Kyiv \
    "${ARCHIVE_ARGS[@]}" "${SEASONAL_ARGS[@]}" | tee "$export_log"

"$PY" - "$tmp" "$ARCHIVE_DELIVERY" "$PREMATCH_V7" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt", encoding="utf-8") as f:
    p = json.load(f)
expected = 6 if sys.argv[2] == "1" else 7 if sys.argv[3] == "1" else 5
assert p.get("schema_version") == expected
if sys.argv[2] == "1":
    a = p["sections"].get("provider_data.ProductEntity")
    assert a is not None and a["through_id"] >= a["after_id"]
    print("PROVIDER DELIVERY: observations=%d cursor=%d..%d" % (
        len(a["rows"]), a["after_id"], a["through_id"],
    ))
elif expected == 7:
    assert "predictions.ApiFootballPredictionSnapshot" in p["sections"]
    assert "predictions.ApiFootballInjurySnapshot" in p["sections"]
else:
    assert "predictions.ApiFootballPredictionSnapshot" not in p["sections"]
    assert "predictions.ApiFootballInjurySnapshot" not in p["sections"]
assert p.get("kind") != "live_delta_v1"
sections = p["sections"]
matches = sections["football.Match"]["rows"]
squads = sections["web.TeamRoster"]["rows"]
logos = sections.get("web.TeamLogo", {}).get("rows", [])
if len(matches) < 20:
    raise SystemExit("FULL PRODUCT: suspiciously small match population")
print("FULL PRODUCT: matches=%s rosters=%s PFL_rosters=%s" % (
    len(matches), len(squads),
    sum(r["provider"] == "pfl_official" for r in squads),
))
print("FULL PRODUCT: verified PFL club logos=%s" % len(logos))
PY

rsync -az --chmod=F640 \
    -e "ssh -i $KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
    "$tmp" "magicsync@$HOST:$REMOTE"
IMPORT_LOG="$(ssh -i "$KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
    "magicsync@$HOST" \
    'before=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log 2>/dev/null || echo missing); before_sig=$(printf %s "$before" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1); started=$(/usr/bin/date +%s); sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && after=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log) && after_sig=$(printf %s "$after" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1) && log_mtime=$(/usr/bin/stat -c %Y /var/lib/magicscore-product-import/last-run.log) && echo "CONTROL_REMOTE_LOG started=$started mtime=$log_mtime before=$before_sig after=$after_sig" && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')"

# A successful oneshot is not an import ACK. The importer log itself must have
# been rewritten during this SSH invocation, then contain the exact schema/kind.
# systemctl start of the ONESHOT importer returns nonzero on import failure.
# IMPORTANT: never advance local cursor at rsync time; only after successful
# remote import. Schema v6 forces outdated VPS importers to fail closed.
if [[ "$ARCHIVE_DELIVERY" == 1 ]]; then
    EXPECTED_ACK='PRODUCT_SYNC_ACK schema=6 kind=product_snapshot_v1 result=success'
elif [[ "$PREMATCH_V7" == 1 ]]; then
    EXPECTED_ACK='PRODUCT_SYNC_ACK schema=7 kind=product_snapshot_v1 result=success'
else
    EXPECTED_ACK='PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success'
fi
magicscore_verify_remote_ack "$IMPORT_LOG" "$EXPECTED_ACK" || {
    echo "FULL PRODUCT: missing current-invocation exact Product Sync ACK" >&2
    exit 1
}

if [[ "$ARCHIVE_DELIVERY" == 1 ]]; then
    grep -Fxq \
        'PRODUCT_SYNC_ACK schema=6 kind=product_snapshot_v1 result=success' \
        <<<"$IMPORT_LOG" || {
        echo "FULL PRODUCT: missing current-invocation provider schema-v6 ACK; cursor unchanged" >&2
        exit 1
    }
    next="$("$PY" - "$tmp" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt", encoding="utf-8") as f:
    p = json.load(f)
if p.get("schema_version") != 6:
    raise SystemExit("Invalid provider delivery acknowledgment")
s = p["sections"]["provider_data.ProductEntity"]
assert isinstance(s["through_id"], int) and s["through_id"] >= s["after_id"]
print(s["through_id"])
PY
)"
    mkdir -p "$(dirname "$CURSOR_FILE")"
    pointer="$(mktemp "${CURSOR_FILE}.XXXXXX")"
    printf '%s\n' "$next" > "$pointer"
    chmod 600 "$pointer"
    mv -f "$pointer" "$CURSOR_FILE"
    echo "PROVIDER DELIVERY: IMPORTED; COMMITTED CURSOR=$next"
elif [[ "$PREMATCH_V7" == 1 ]]; then
    # Fail closed. Never retry/fallback to v5 after a v7 transfer/import error.
    grep -Eq '^PREMATCH_T48_ACK schema=7 predictions=[0-9]+ injuries=[0-9]+ result=success$' \
        <<<"$IMPORT_LOG" || {
        echo "FULL PRODUCT: missing current-invocation prematch v7 ACK; no v5 fallback" >&2
        exit 1
    }
    grep -E '^PREMATCH_T48_ACK ' <<<"$IMPORT_LOG"
fi

# Parse only the locally generated seasonal batch metadata and advance
# the pointer after an exact successful schema-v5 importer acknowledgment.
# A terminal page resets to zero so all leagues are periodically revisited.
# The opt-in file provides an immediate fail-closed rollback to regular 14d.
if [[ "$ARCHIVE_DELIVERY" == 0 && "$PREMATCH_V7" == 0 && -f "$SEASONAL_ENABLE_FILE" ]]; then
    seasonal_next="$("$PY" - "$export_log" "$seasonal_after" <<'PY'
import re, sys
lines = open(sys.argv[1], encoding="utf-8").read().splitlines()
found = [s for s in lines if s.startswith("SEASONAL_CALENDAR_EXPORT ")]
if len(found) != 1:
    raise SystemExit("FULL PRODUCT: missing unique seasonal export evidence")
m = re.fullmatch(
    r"SEASONAL_CALENDAR_EXPORT after=([0-9]+) through=([0-9]+) "
    r"rows=([0-9]+) has_more=([01])", found[0],
)
if not m or int(m[1]) != int(sys.argv[2]) or int(m[3]) > 2000:
    raise SystemExit("FULL PRODUCT: invalid seasonal batch metadata")
if (int(m[4]) == 1) != (int(m[2]) > 0):
    raise SystemExit("FULL PRODUCT: seasonal cursor/has_more mismatch")
print(int(m[2]))
PY
)"
    mkdir -p "$(dirname "$SEASONAL_CURSOR_FILE")"
    new_cursor="$(mktemp "${SEASONAL_CURSOR_FILE}.XXXXXX")"
    printf '%s\n' "$seasonal_next" >"$new_cursor"
    chmod 600 "$new_cursor"
    mv -f "$new_cursor" "$SEASONAL_CURSOR_FILE"
    echo "SEASONAL_CALENDAR: VPS_ACK_OK after=$seasonal_after next=$seasonal_next"
fi

# Only the ordinary schema-5 full snapshot owns the Control Center Full Sync
# receipt. Provider and prematch invocations must not overwrite its evidence.
if [[ "$ARCHIVE_DELIVERY" == 0 && "$PREMATCH_V7" == 0 ]]; then
    mkdir -p "$(dirname "$FULL_RECEIPT_FILE")"
    "$PY" - "$tmp" "$FULL_RECEIPT_FILE" <<'PY'
import gzip, hashlib, json, os, sys, tempfile, uuid
from datetime import datetime, timezone

source, target = sys.argv[1:]
with open(source, "rb") as stream:
    source_sha = hashlib.sha256(stream.read()).hexdigest()
with gzip.open(source, "rt", encoding="utf-8") as stream:
    payload = json.load(stream)
objects = sum(len(section.get("rows", ())) for section in payload["sections"].values())
now = datetime.now(timezone.utc).isoformat()
receipt = {
    "version": 1, "name": "product_sync",
    "last_success_at": now, "received_at": now,
    "schema": 5, "kind": "product_snapshot_v1",
    "run_id": str(uuid.uuid4()), "source_sha": source_sha,
    "objects": objects,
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
fi
echo "FULL PRODUCT: TRANSFERRED AND IMPORT COMPLETED"
if [[ "$ARCHIVE_DELIVERY" == 1 ]]; then
    IMPORT_SCHEMA=6
elif [[ "$PREMATCH_V7" == 1 ]]; then
    IMPORT_SCHEMA=7
else
    IMPORT_SCHEMA=5
fi
echo "PRODUCT_SYNC_ACK importer=magicscore-product-import.service schema=$IMPORT_SCHEMA result=success"
