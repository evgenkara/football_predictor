#!/usr/bin/env bash
# PR #142: fix the ACTUAL free odds runtime wrapper under /etc/magicscore.
# One offline test gate. No immediate external provider calls.
set -Eeuo pipefail
umask 077

ROOT=/data/projects/football_predictor
TARGET=/etc/magicscore/free-odds-from-delivery.sh
SERVICE=magicscore-free-odds.service
EXPECTED="${MAGICSCORE_ODDS_FIX_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]] || {
    echo "ODDS_INSTALL=REFUSED missing exact PR SHA" >&2
    exit 2
}
test -x "$ROOT/.venv/bin/python" && test -e "$ROOT/.git"
TMP="$(mktemp -d /tmp/magicscore-free-odds-fix.XXXXXXXX)"
WT="$TMP/wt"
CHANGED=0
finish() {
    local code=$?
    trap - EXIT
    if ((code != 0 && CHANGED)); then
        sudo cp -p "$TMP/original" "$TARGET" || :
        echo "FREE_ODDS_ROLLBACK=RESTORED" >&2
    fi
    if [[ -d "$WT" ]]; then
        git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :
    fi
    rm -rf "$TMP"
    exit "$code"
}
trap finish EXIT
trap 'exit 130' INT TERM

echo "===== 1. PIN EXACT PR #142 ====="
git -C "$ROOT" fetch origin refs/pull/142/head
test "$(git -C "$ROOT" rev-parse FETCH_HEAD)" = "$EXPECTED"
git -C "$ROOT" worktree add --detach "$WT" "$EXPECTED" >/dev/null

echo "===== 2. ONE OFFLINE TEST GATE ====="
(
    cd "$WT"
    "$ROOT/.venv/bin/python" -B -m unittest discover -s tests/safe \
        -p 'test_free_odds*.py' -v
    bash -n scripts/magicscore_free_odds_from_delivery.sh
)
echo "ODDS_TEST_GATE=PASS"

echo "===== 3. CHECK REAL SYSTEMD WRAPPER AND PIN ====="
EXEC="$(systemctl show "$SERVICE" -p ExecStart --value --no-pager)"
if [[ "$EXEC" != *"argv[]=/bin/bash $TARGET "* ]]; then
    echo "ODDS_PRECHECK=REFUSED service no longer invokes $TARGET" >&2
    exit 3
fi
sudo test -f "$TARGET"
if sudo test -L "$TARGET"; then
    echo "ODDS_PRECHECK=REFUSED unexpected symlink" >&2
    exit 3
fi
# Never replace an unknown wrapper or worktree; these are the exact
# operator-observed legacy guards and source invocations.
for needle in \
    'WT=/data/projects/football_predictor_delivery' \
    'git -C "$WT" rev-parse origin/main' \
    'MAGICSCORE_FREE_ODDS_COLLECT_ENABLED' \
    'collect_soccer_odds_feeds' \
    'collect_propline_extended --apply'; do
    if ! sudo grep -Fq "$needle" "$TARGET"; then
        echo "ODDS_PRECHECK=REFUSED unfamiliar deployed wrapper" >&2
        exit 3
    fi
done
sudo bash -n "$TARGET"
test -f "$ROOT/.env"
# Product Sync and free-odds must agree on ONE immutable delivery commit.
# Validate with dotenv, as the systemd service reads this same .env; never
# log any credential, pin value, or Python exception body.
"$ROOT/.venv/bin/python" -B - "$ROOT" <<'PY' || {
from dotenv import dotenv_values
from pathlib import Path
import re
import subprocess
import sys
root = Path(sys.argv[1])
pin = dotenv_values(root / ".env").get("MAGICSCORE_PROVIDER_DELIVERY_SHA")
if not isinstance(pin, str) or not re.fullmatch(r"[0-9a-f]{40}", pin):
    print("ODDS_PRECHECK=REFUSED missing delivery pin", file=sys.stderr)
    raise SystemExit(3)
wt = "/data/projects/football_predictor_delivery"
head = subprocess.run(
    ["git", "-C", wt, "rev-parse", "HEAD"],
    text=True, capture_output=True, check=False,
)
if head.returncode or head.stdout.strip() != pin:
    print("ODDS_PRECHECK=REFUSED delivery HEAD differs from configured pin", file=sys.stderr)
    raise SystemExit(3)
moving = subprocess.run(
    ["git", "-C", wt, "rev-parse", "origin/main"],
    text=True, capture_output=True, check=False,
)
status = (
    "MATCH" if moving.returncode == 0 and moving.stdout.strip() == pin
    else "DIFFERENT_OR_UNAVAILABLE"
)
print("DELIVERY_PIN=VERIFIED MOVING_MAIN=" + status)
PY
    exit 3
}
sudo cp -p "$TARGET" "$TMP/original"
BEFORE="$(sudo sha256sum "$TARGET" | awk '{print $1}')"
echo "ODDS_PRECHECK=PASS runtime=$TARGET"

echo "===== 4. ATOMIC REPLACEMENT; NO SERVICE RESTART ====="
exec 9>"$ROOT/logs/magicscore_free_odds.lock"
flock -w 50 9 || {
    echo "ODDS_INSTALL=DEFERRED collection lock busy" >&2
    exit 4
}
CURRENT="$(sudo sha256sum "$TARGET" | awk '{print $1}')"
if [[ "$CURRENT" != "$BEFORE" ]]; then
    echo "ODDS_INSTALL=REFUSED runtime modified concurrently" >&2
    exit 3
fi
sudo install -m 0755 \
    "$WT/scripts/magicscore_free_odds_from_delivery.sh" \
    "$TARGET.new.$$"
CHANGED=1
sudo mv -f "$TARGET.new.$$" "$TARGET"
sudo bash -n "$TARGET"
CHANGED=0
echo "FREE_ODDS_WRAPPER=INSTALLED DELIVERY_PIN=IMMUTABLE QUOTAS=UNCHANGED SERVICE=UNCHANGED VPS=UNTOUCHED"
