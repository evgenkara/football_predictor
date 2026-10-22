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
    bash -n scripts/install_free_odds_failure_isolation.sh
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
DELIVERY=/data/projects/football_predictor_delivery
# The delivery worktree is deliberately pinned by the deployed code, not
# by the moving origin/main ref. Its actual clean commit becomes the new
# free-odds-only embedded immutable pin. No .env edits or Product Sync changes.
DELIVERY_SHA="$(git -C "$DELIVERY" rev-parse --verify 'HEAD^{commit}')" || {
    echo "ODDS_PRECHECK=REFUSED delivery checkout unavailable" >&2
    exit 3
}
if [[ ! "$DELIVERY_SHA" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ODDS_PRECHECK=REFUSED invalid delivery commit" >&2
    exit 3
fi
DELIVERY_DIRTY="$(git -C "$DELIVERY" status --porcelain --untracked-files=no)" || {
    echo "ODDS_PRECHECK=REFUSED cannot inspect delivery cleanliness" >&2
    exit 3
}
if [[ -n "$DELIVERY_DIRTY" ]]; then
    echo "ODDS_PRECHECK=REFUSED delivery has modified tracked files" >&2
    exit 3
fi
MOVING_MAIN="$(git -C "$DELIVERY" rev-parse --verify origin/main 2>/dev/null)" || MOVING_MAIN=""
if [[ "$MOVING_MAIN" == "$DELIVERY_SHA" ]]; then
    echo "DELIVERY_PIN=VERIFIED MOVING_MAIN=MATCH"
else
    echo "DELIVERY_PIN=VERIFIED MOVING_MAIN=DIFFERENT_OR_UNAVAILABLE"
fi
# Substitute exactly one placeholder with this exact SHA before making
# any change to /etc. Refuse missing/duplicated template markers.
"$ROOT/.venv/bin/python" -B - \
    "$WT/scripts/magicscore_free_odds_from_delivery.sh" \
    "$TMP/staged" "$DELIVERY_SHA" <<'PY'
from pathlib import Path
import re
import sys
src, dest, sha = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
placeholder = "__MAGICSCORE_FREE_ODDS_DELIVERY_COMMIT__"
data = src.read_text(encoding="utf-8")
if not re.fullmatch(r"[0-9a-f]{40}", sha) or data.count(placeholder) != 1:
    raise SystemExit("ODDS_PRECHECK=REFUSED invalid immutable-pin template")
dest.write_text(data.replace(placeholder, sha), encoding="utf-8")
PY
bash -n "$TMP/staged"
grep -Fq "PIN=\"$DELIVERY_SHA\"" "$TMP/staged" || {
    echo "ODDS_PRECHECK=REFUSED installed pin differs from checked HEAD" >&2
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
# The delivery worktree must still be the same clean commit when the new
# pinned wrapper is published. A concurrent checkout does not get blessed.
CURRENT_DELIVERY_SHA="$(git -C "$DELIVERY" rev-parse --verify 'HEAD^{commit}')" || {
    echo "ODDS_INSTALL=REFUSED delivery disappeared" >&2
    exit 3
}
CURRENT_DELIVERY_DIRTY="$(git -C "$DELIVERY" status --porcelain --untracked-files=no)" || {
    echo "ODDS_INSTALL=REFUSED cannot recheck delivery status" >&2
    exit 3
}
if [[ "$CURRENT_DELIVERY_SHA" != "$DELIVERY_SHA" || -n "$CURRENT_DELIVERY_DIRTY" ]]; then
    echo "ODDS_INSTALL=REFUSED delivery changed after precheck" >&2
    exit 3
fi
sudo install -m 0755 \
    "$TMP/staged" \
    "$TARGET.new.$BASHPID"
CHANGED=1
sudo mv -f "$TARGET.new.$BASHPID" "$TARGET"
sudo bash -n "$TARGET"
CHANGED=0
echo "FREE_ODDS_WRAPPER=INSTALLED DELIVERY_PIN=IMMUTABLE QUOTAS=UNCHANGED SERVICE=UNCHANGED VPS=UNTOUCHED"
