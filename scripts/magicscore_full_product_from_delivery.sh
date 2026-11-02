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

test -x "$PY"
test -r "$KEY"
test -f "$WT/.env"
test "$(git -C "$WT" branch --show-current)" = main
git -C "$WT" merge-base --is-ancestor origin/main HEAD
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
)
product_dirty="$(git -C "$WT" status --porcelain --untracked-files=no -- \
    "${FULL_PRODUCT_CRITICAL_PATHS[@]}")"
if [[ -n "$product_dirty" ]]; then
    printf 'FULL PRODUCT BLOCKED: local export/runtime dependencies modified:\\n%s\\n' "$product_dirty" >&2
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
trap 'rm -f "$tmp"' EXIT
cd "$WT"
"$PY" -B manage.py export_magicscore_product \
    --output "$tmp" --past-days 3 --future-days 14 \
    --future-calendar-timezone Europe/Kyiv \
    "${ARCHIVE_ARGS[@]}"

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
    'sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')"

# systemctl start of the ONESHOT importer returns nonzero on import failure.
# IMPORTANT: never advance local cursor at rsync time; only after successful
# remote import. Schema v6 forces outdated VPS importers to fail closed.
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
echo "FULL PRODUCT: TRANSFERRED AND IMPORT COMPLETED"
if [[ "$ARCHIVE_DELIVERY" == 1 ]]; then
    IMPORT_SCHEMA=6
elif [[ "$PREMATCH_V7" == 1 ]]; then
    IMPORT_SCHEMA=7
else
    IMPORT_SCHEMA=5
fi
echo "PRODUCT_SYNC_ACK importer=magicscore-product-import.service schema=$IMPORT_SCHEMA result=success"
