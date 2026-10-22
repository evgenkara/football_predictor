#!/usr/bin/env bash
# Activate existing T24 600/day budget under paid P1 priority without
# touching quota files, player archival workers, LIVE timer or cloud VPS.
set -Eeuo pipefail
umask 077

ROOT=/data/projects/football_predictor
EXPECTED="${MAGICSCORE_T24_QUOTA_EXPECTED_SHA:-}"
BASE=0e3c4749af1b7b88a8b2d17496e78594a467df29
TIMER=magicscore-t24-odds.timer
SERVICE=magicscore-t24-odds.service
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]] || {
    echo "T24_QUOTA_INSTALL=REFUSED missing exact PR SHA" >&2
    exit 2
}
cd "$ROOT"
test -e .git && test -x .venv/bin/python
test -f .env && test -f logs/api_football_quota.json
TIMER_WAS_ACTIVE="$(systemctl show "$TIMER" -p ActiveState --value --no-pager)"
TIMER_WAS_ENABLED="$(systemctl is-enabled "$TIMER" 2>/dev/null || true)"
TIMER_PAUSED=0
TMP="$(mktemp -d /tmp/magicscore-t24-quota.XXXXXXXX)"
WT="$TMP/pr"
APPLIED=0
finish() {
    local rc=$?
    trap - EXIT
    if ((rc != 0 && APPLIED)); then
        for item in quota paid_quota_policy; do
            cp -p "$TMP/original.$item.py" \
                "$ROOT/data_collector/api_football/$item.py" || :
        done
        echo "T24_QUOTA_ROLLBACK=ORIGINAL_SOURCES_RESTORED" >&2
    fi
    if ((rc != 0 && TIMER_PAUSED)); then
        # Restore the operator's original timer state on ANY failure,
        # including a failed preflight, lock timeout or unsuccessful smoke.
        if [[ "$TIMER_WAS_ENABLED" == enabled ]]; then
            sudo systemctl enable "$TIMER" >/dev/null 2>&1 || :
        fi
        if [[ "$TIMER_WAS_ACTIVE" == active ]]; then
            sudo systemctl start "$TIMER" >/dev/null 2>&1 || :
        fi
        echo "T24_QUOTA_ROLLBACK=PREVIOUS_TIMER_STATE_RESTORED" >&2
    fi
    if [[ -d "$WT" ]]; then
        git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :
    fi
    rm -rf "$TMP"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT TERM

echo "===== 1. EXACT GITHUB PR #143 PIN ====="
git fetch origin refs/pull/143/head
test "$(git rev-parse FETCH_HEAD)" = "$EXPECTED"
git worktree add --detach "$WT" "$EXPECTED" >/dev/null

echo "===== 2. PRESERVE ACTUAL LOCAL QUOTA SOURCES ====="
for item in quota paid_quota_policy; do
    target="$ROOT/data_collector/api_football/$item.py"
    test -f "$target" && test -w "$target"
    cp -p "$target" "$TMP/original.$item.py"
    git -C "$WT" show "$BASE:data_collector/api_football/$item.py" > "$TMP/base.$item.py"
    git -C "$WT" show "$EXPECTED:data_collector/api_football/$item.py" > "$TMP/target.$item.py"
    if ! git merge-file -p \
        "$TMP/original.$item.py" "$TMP/base.$item.py" "$TMP/target.$item.py" \
        > "$TMP/staged.$item.py"; then
        echo "T24_QUOTA_PREFLIGHT=REFUSED overlapping local $item modifications" >&2
        exit 3
    fi
done
"$ROOT/.venv/bin/python" -B - \
    "$TMP/staged.quota.py" "$TMP/staged.paid_quota_policy.py" <<'PY'
import ast
import sys
from pathlib import Path

quota, paid = (Path(p).read_text() for p in sys.argv[1:])
ast.parse(quota)
ast.parse(paid)
assert 'self.consumer == "odds"' in quota
assert 'paid_priority_floor(state, "odds")' in quota
assert 'exempt="odds", protect_players=False' in paid
assert 'BUFFER = 6700' in paid
assert 'MATCH_CENTER = 10000' in paid
assert 'CALENDAR_TARGET = 4000' in paid
assert 'PLAYER_TARGET = 48000' in paid
print("T24_QUOTA_SAFETY=PASS LIVE/CALENDAR/BUFFER/PLAYER_CAP=UNCHANGED")
PY

test "$(systemctl show "$SERVICE" -p LoadState --value --no-pager)" = loaded
test "$TIMER_WAS_ACTIVE" = active
test -f /etc/magicscore/api-football-t24-odds.sh
sudo grep -Fq 'API_FOOTBALL_QUOTA_CONSUMER=odds' \
    /etc/magicscore/api-football-t24-odds.sh
sudo grep -Fq -- '--skip-research-archive' \
    /etc/magicscore/api-football-t24-odds.sh
# Observe existing finite memory limit. No further cgroup changes.
test "$(systemctl show "$SERVICE" -p MemoryMax --value --no-pager)" = 2097152000
echo "T24_QUOTA_PREFLIGHT=PASS"

# Stop only T24 AFTER all read-only preflight checks have succeeded.
# Mark first so even a partial systemctl failure restores prior state.
TIMER_PAUSED=1
sudo systemctl disable --now "$TIMER"
test "$(systemctl show "$TIMER" -p ActiveState --value --no-pager)" = inactive
echo "T24_TIMER=PAUSED"

echo "===== 3. INSTALL TWO TARGETED PYTHON CHANGES ====="
# Use the same odds collection file lock; never hold it across the smoke.
exec 9>"$ROOT/logs/api_football_collection.lock"
flock -w 25 9 || { echo "T24_QUOTA_INSTALL=DEFERRED lock busy"; exit 4; }
for item in quota paid_quota_policy; do
    target="$ROOT/data_collector/api_football/$item.py"
    cmp -s "$TMP/original.$item.py" "$target" || {
        echo "T24_QUOTA_INSTALL=REFUSED $item changed concurrently" >&2
        exit 3
    }
done
APPLIED=1
for item in quota paid_quota_policy; do
    target="$ROOT/data_collector/api_football/$item.py"
    install -m 0644 "$TMP/staged.$item.py" "$target.new.$BASHPID"
    mv -f "$target.new.$BASHPID" "$target"
done
flock -u 9
exec 9>&-

echo "===== 4. SINGLE OFFLINE TEST GATE ON ACTIVE LOCAL CODE ====="
PYTHONPATH="$ROOT" "$ROOT/.venv/bin/python" -B \
    "$WT/tests/safe/test_paid_t24_odds_priority.py" -v
echo "T24_QUOTA_TEST_GATE=PASS"
# Read-only ledger projection: distinguish provider exhaustion from a
# product priority blockage. No provider call or quota credit happens here.
PYTHONPATH="$ROOT" "$ROOT/.venv/bin/python" -B - <<'PY'
import json
from pathlib import Path
from data_collector.api_football.paid_quota_policy import (
    active, priority_floor,
)
state = json.loads(Path("logs/api_football_quota.json").read_text())
if active(state):
    floor = priority_floor(state, "odds")
    left = state["remaining"]
    print(f"T24_QUOTA_FORECAST=VERIFIED remaining={left} protected_floor={floor} odds_headroom={max(0,left-floor)}")
else:
    print("T24_QUOTA_FORECAST=UNVERIFIED provider /status baseline required before any debit")
PY

echo "===== 5. ONE REAL T24 CYCLE; MAX 12 PAID API REQUESTS ====="
SINCE="$(date '+%Y-%m-%d %H:%M:%S')"
sudo systemctl reset-failed "$SERVICE"
if ! sudo systemctl start "$SERVICE"; then
    journalctl -u "$SERVICE" --since "$SINCE" --no-pager -o cat \
        | grep -E '^T24 ODDS:|^API requests:|^Stop reason:|^Available:|^Created:|^Daily remaining:|^ODDS_MICROSTRUCTURE|^magicscore-t24' || :
    echo "T24_QUOTA_SMOKE=FAILED; reverting sources and keeping timer disabled" >&2
    exit 5
fi
JOURNAL="$(journalctl -u "$SERVICE" --since "$SINCE" --no-pager -o cat)"
printf '%s\n' "$JOURNAL" \
    | grep -E '^T24 ODDS:|^Candidates:|^Created:|^Available:|^API requests:|^Daily remaining:|^Stop reason:|^ODDS_MICROSTRUCTURE' || :
REQUESTS="$(printf '%s\n' "$JOURNAL" | awk '/^API requests:/ {print $3}' | tail -1)"
if [[ "$REQUESTS" =~ ^[0-9]+$ && "$REQUESTS" -gt 0 ]]; then
    echo "T24_QUOTA_CAPTURE=HTTP_ATTEMPTED requests=$REQUESTS"
else
    echo "T24_QUOTA_CAPTURE=NO_HTTP_OR_UNOBSERVED (see stop reason above)"
fi
echo "T24_QUOTA_SMOKE=SUCCESS"

sudo systemctl enable --now "$TIMER"
test "$(systemctl show "$TIMER" -p ActiveState --value --no-pager)" = active
APPLIED=0
TIMER_PAUSED=0
echo "T24_QUOTA_PRIORITY=INSTALLED TIMER=ACTIVE OTHER_QUOTAS=UNCHANGED VPS=UNTOUCHED"
