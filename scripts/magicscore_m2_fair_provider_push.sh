#!/usr/bin/env bash
# M2: equal scheduled access to source-native Product Sync v6 across nine sources.
# A provider's large history cannot consume another provider's source cursor.
# Disabled until schema-v6 importer, restricted SSH and immutable checkout
# have been separately confirmed. This never calls football data APIs.
set -Eeuo pipefail
umask 077

BASE=/data/projects/football_predictor
WT="${MAGICSCORE_M2_FAIR_WT:-/data/projects/football_predictor}"
PY="$BASE/.venv/bin/python"
SSH_KEY=/home/karabass/.ssh/magicscore_product_sync
REMOTE=magicsync@173.212.235.213
REMOTE_FILE=/var/lib/magicscore-sync/inbox/product.json.gz
STATE_DIR="$BASE/artifacts/provider_product_delivery/m2_fair_v1"
LOCK=/tmp/magicscore-product-sync.lock
source "$BASE/scripts/control_delivery_ack.sh"
source "$BASE/scripts/magicscore_m2_delivery_preflight.sh"
DEADLINE_SECONDS=240
# One unexpectedly slow local export must not monopolize all nine lanes.
M2_EXPORT_TIMEOUT_SECONDS=20
SOURCES=(
  api_football bsd_football goal_api jleague_official promiedos
  pfl_official beton_altenar the_odds_api propline
)

if [[ "${MAGICSCORE_M2_FAIR_ENABLE:-0}" != 1 ]]; then
  echo "M2 FAIR DELIVERY: disabled until v6 production gate"
  exit 0
fi
[[ -x "$PY" ]] || { echo "M2 FAIR BLOCKED: missing Python venv" >&2; exit 1; }
[[ -r "$SSH_KEY" ]] || { echo "M2 FAIR BLOCKED: missing SSH identity" >&2; exit 1; }
[[ -f "$WT/.env" ]] || { echo "M2 FAIR BLOCKED: missing checkout .env" >&2; exit 1; }
m2_delivery_preflight "$WT" || exit 1

exec 9>"$LOCK"
if ! flock -n 9; then
  echo "M2 FAIR DELIVERY: existing Product Sync owns shared lock"
  exit 0
fi

mkdir -p "$STATE_DIR"
START_FILE="$STATE_DIR/next_source"
START=0
[[ ! -s "$START_FILE" ]] || START="$(cat "$START_FILE")"
[[ "$START" =~ ^[0-8]$ ]] || { echo "M2 invalid rotation cursor" >&2; exit 2; }

# Rotate START before attempting any transport, so a failed/slow provider
# cannot permanently starve the other eight in future timer invocations.
atomic_cursor() {
  local path="$1" val="$2" tmp
  tmp="$(mktemp "$path.XXXXXX")"
  printf '%s\n' "$val" > "$tmp"
  chmod 0600 "$tmp"
  mv -f "$tmp" "$path"
}
atomic_cursor "$START_FILE" "$(((START + 1) % 9))"

TMP="$(mktemp /tmp/magicscore-m2-provider.XXXXXX.json.gz)"
trap 'rm -f "$TMP"' EXIT
cd "$WT"
COUNT=0
ACK=0
FAILED=0

for ((offset=0; offset<9; offset++)); do
  slug="${SOURCES[$(((START + offset) % 9))]}"
  if (( SECONDS >= DEADLINE_SECONDS )); then
    echo "M2 FAIR DELIVERY: time budget exhausted; remaining lanes next run"
    break
  fi
  CURSOR_FILE="$STATE_DIR/$slug.cursor"
  CURSOR=0
  [[ ! -s "$CURSOR_FILE" ]] || CURSOR="$(cat "$CURSOR_FILE")"
  if [[ ! "$CURSOR" =~ ^(0|[1-9][0-9]*)$ ]]; then
    echo "M2 FAIR DELIVERY: invalid cursor for $slug" >&2
    FAILED=$((FAILED + 1))
    continue
  fi

  # If a lane fails, leave its cursor untouched, report it and proceed to
  # the next lane rather than letting one provider block all other sources.
  if ! (
    set -Eeuo pipefail
    rm -f "$TMP"
    if timeout --signal=TERM --kill-after=2s "${M2_EXPORT_TIMEOUT_SECONDS}s" \
      "$PY" -B manage.py export_magicscore_provider_delta \
      --provider "$slug" --after-id "$CURSOR" --output "$TMP" >/dev/null; then
      :
    else
      result=$?
      echo "M2 $slug EXPORT_FAILED status=$result max_seconds=$M2_EXPORT_TIMEOUT_SECONDS" >&2
      exit 1
    fi

    next="$("$PY" - "$TMP" "$CURSOR" "$slug" <<'PY'
import gzip, json, sys
with gzip.open(sys.argv[1], "rt", encoding="utf-8") as f:
    p = json.load(f)
assert p["schema_version"] == 6 and p["kind"] == "provider_archive_delta_v1"
assert set(p["sections"]) == {"provider_data.ProductEntity"}
s = p["sections"]["provider_data.ProductEntity"]
assert s["after_id"] == int(sys.argv[2])
assert type(s["through_id"]) is int and s["through_id"] >= s["after_id"]
assert len(s["rows"]) <= 300
skipped = s.get("skipped_count", 0)
assert type(skipped) is int and 0 <= skipped <= 300
assert len(s["rows"]) + skipped <= 300
assert all(r["provider_slug"] == sys.argv[3] for r in s["rows"])
assert all(type(r["source_observation_id"]) is int
           and s["after_id"] < r["source_observation_id"] <= s["through_id"]
           for r in s["rows"])
if s["rows"] and skipped == 0:
    assert s["rows"][-1]["source_observation_id"] == s["through_id"]
if s["rows"] or skipped:
    assert s["through_id"] > s["after_id"]
else:
    assert s["through_id"] == s["after_id"]
print(s["through_id"])
PY
)" || exit 1
    if [[ "$next" == "$CURSOR" ]]; then
      echo "M2 $slug EMPTY cursor=$CURSOR"
      exit 0
    fi

    # Even a fully policy-filtered page gets a remote importer ACK. The
    # durable cursor never skips a page when the importer is unavailable.
    rsync -az --chmod=F640 \
      -e "ssh -i $SSH_KEY -o BatchMode=yes -o StrictHostKeyChecking=yes" \
      "$TMP" "$REMOTE:$REMOTE_FILE" || exit 1
    # An on-demand systemctl start is NOT a durable import ACK. Verify the
    # current invocation's remote log fingerprint + exact schema-v6 ACK
    # BEFORE committing the M2 source cursor (same contract as provider sync).
    IMPORT_LOG="$(ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=yes \
      "$REMOTE" \
      'before=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log 2>/dev/null || echo missing); before_sig=$(printf %s "$before" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1); started=$(/usr/bin/date +%s); sudo /usr/bin/systemctl start magicscore-product-import.service && test "$(/usr/bin/systemctl show magicscore-product-import.service -p Result --value)" = success && after=$(/usr/bin/stat -c "%y:%s:%i" /var/lib/magicscore-product-import/last-run.log) && after_sig=$(printf %s "$after" | /usr/bin/sha256sum | /usr/bin/cut -d" " -f1) && log_mtime=$(/usr/bin/stat -c %Y /var/lib/magicscore-product-import/last-run.log) && echo "CONTROL_REMOTE_LOG started=$started mtime=$log_mtime before=$before_sig after=$after_sig" && /usr/bin/cat /var/lib/magicscore-product-import/last-run.log')" || exit 1
    magicscore_verify_remote_ack "$IMPORT_LOG" \
      'PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success' || {
      echo "M2 FAIR BLOCKED: missing current-invocation schema-v6 ACK; cursor unchanged" >&2
      exit 1
    }
    atomic_cursor "$CURSOR_FILE" "$next" || exit 1
    echo "M2 $slug ACK cursor=$CURSOR->$next"
  ); then
    FAILED=$((FAILED + 1))
    echo "M2 $slug FAILED (cursor unchanged)" >&2
  else
    ACK=$((ACK + 1))
  fi
  COUNT=$((COUNT + 1))
done

echo "M2 FAIR DELIVERY: served=$COUNT acknowledged_or_empty=$ACK failed=$FAILED HTTP_TO_PROVIDERS=0"
(( FAILED == 0 ))
