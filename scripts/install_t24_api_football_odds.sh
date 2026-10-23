#!/usr/bin/env bash
# Exactly pinned GitHub patch; 1 offline test gate; no provider HTTP until smoke.
set -Eeuo pipefail
umask 077
ROOT=/data/projects/football_predictor
EXPECTED="${MAGICSCORE_T24_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ ]] || {
    echo "T24_INSTALL=REFUSED missing immutable expected SHA" >&2
    exit 2
}
test -e "$ROOT/.git" && test -x "$ROOT/.venv/bin/python"
cd "$ROOT"

TMP="$(mktemp -d /tmp/magicscore-t24-odds.XXXXXXXX)"
WT="$TMP/worktree"
CHANGED=0
INSTALLED=0
SERVICE=magicscore-t24-odds.service
TIMER=magicscore-t24-odds.timer
SCRIPT=/etc/magicscore/api-football-t24-odds.sh
SERVICE_DST=/etc/systemd/system/$SERVICE
TIMER_DST=/etc/systemd/system/$TIMER
cleanup() {
    local rc=$?
    trap - EXIT
    if ((rc != 0 && CHANGED)); then
        sudo systemctl disable --now "$TIMER" >/dev/null 2>&1 || :
        sudo rm -f "$SCRIPT" "$SERVICE_DST" "$TIMER_DST"
        sudo systemctl daemon-reload || :
        echo "T24_ROLLBACK=REMOVED_NEW_RUNTIME" >&2
    fi
    if [[ -d "$WT" ]]; then
        git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :
    fi
    rm -rf "$TMP"
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "===== 1. GITHUB PIN ====="
git -C "$ROOT" fetch origin refs/pull/143/head
test "$(git -C "$ROOT" rev-parse FETCH_HEAD)" = "$EXPECTED"
git -C "$ROOT" worktree add --detach "$WT" "$EXPECTED" >/dev/null

echo "===== 2. ONE OFFLINE GATE ====="
(
  cd "$WT"
  "$ROOT/.venv/bin/python" -B -m unittest discover -s tests/safe \
    -p test_t24_odds_activation.py -v
  bash -n scripts/magicscore_api_football_t24_odds.sh
  bash -n scripts/install_t24_api_football_odds.sh
)
echo "T24_OFFLINE_TESTS=PASS"

echo "===== 3. RUNTIME PREFLIGHT (NO HTTP) ====="
test -e "$ROOT/.env" && test -f "$ROOT/manage.py"
test -f "$ROOT/scripts/api_football_quota_policy.sh"
test -d "$ROOT/logs"
test -d /etc/magicscore
test -f "$ROOT/data_collector/management/commands/collect_api_football_odds.py"
for dst in "$SCRIPT" "$SERVICE_DST" "$TIMER_DST"; do
    if sudo test -e "$dst" || sudo test -L "$dst"; then
        echo "T24_PREFLIGHT=REFUSED existing runtime path $dst" >&2
        exit 3
    fi
done
# Compare consumer budgets using the actual root policy. No secrets printed.
(
  PROJECT="$ROOT"
  source "$ROOT/scripts/api_football_quota_policy.sh"
  test "$API_FOOTBALL_DAILY_LIMIT" = 75000
  test "$ODDS_DAILY_MAX" = 600
  "$ROOT/.venv/bin/python" -B - <<'PY'
import json, os
from data_collector.api_football.paid_quota_policy import (
    MATCH_CENTER, PLAYER_TARGET, CALENDAR_TARGET, PAID_LIMIT,
)
b = json.loads(os.environ["API_FOOTBALL_QUOTA_BUDGETS"])
assert PAID_LIMIT == 75000 and MATCH_CENTER == 10000
assert PLAYER_TARGET == 48000 and CALENDAR_TARGET == 4000
assert b["odds"] == 600 and b["odds_retry"] == 1800 and b["odds_m20"] == 1200
print("T24_QUOTA_POLICY=VERIFIED 600/1800/1200 LIVE=10000 PLAYER=48000")
PY
)
echo "T24_PREFLIGHT=PASS"

echo "===== 4. INSTALL SERVICE/TIMER ====="
CHANGED=1
sudo install -m 0755 "$WT/scripts/magicscore_api_football_t24_odds.sh" "$SCRIPT"
sudo install -m 0644 "$WT/deploy/systemd/$SERVICE" "$SERVICE_DST"
sudo install -m 0644 "$WT/deploy/systemd/$TIMER" "$TIMER_DST"
sudo systemctl daemon-reload
sudo systemctl enable --now "$TIMER"
test "$(systemctl show "$TIMER" -p ActiveState --value --no-pager)" = active
INSTALLED=1
CHANGED=0
echo "T24_TIMER=INSTALLED ACTIVE QUOTAS=UNCHANGED LIVE=UNTOUCHED VPS=UNTOUCHED"

echo "===== 5. ONE BOUNDED LIVE SMOKE (<=12 PROVIDER REQUESTS) ====="
if sudo systemctl start "$SERVICE"; then
    echo "T24_FIRST_CYCLE=SUCCESS"
else
    echo "T24_FIRST_CYCLE=ERROR TIMER_ACTIVE=1 inspect the journal below" >&2
fi
journalctl -u "$SERVICE" --no-pager -n 45 -o cat || :
echo "T24_DELIVERY=INSTALLED NEXT_RUNS=EVERY_15_MINUTES"
