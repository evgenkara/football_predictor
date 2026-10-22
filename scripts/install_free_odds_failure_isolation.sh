#!/usr/bin/env bash
# Exact PR pin, one offline test gate, atomic shell replacement. HTTP=0.
set -Eeuo pipefail
umask 077
ROOT=/data/projects/football_predictor
TARGET="$ROOT/scripts/magicscore_free_odds_cycle.sh"
BASE=797e95861950634111bb4097979ffeee831effa8
EXPECTED="${MAGICSCORE_ODDS_FIX_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]] || exit 2
test -x "$ROOT/.venv/bin/python" && test -e "$ROOT/.git"
TMP="$(mktemp -d /tmp/magicscore-odds-fix.XXXXXXXX)"
WT="$TMP/wt"
MODIFIED=0
cleanup() {
  rc=$?
  trap - EXIT
  if ((rc != 0 && MODIFIED)); then
    cp -p "$TMP/old" "$TARGET" || :
    echo "ODDS ROLLBACK=RESTORED" >&2
  fi
  if [[ -d "$WT" ]]; then
    git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :
  fi
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "===== 1. PIN EXACT PR #142 ====="
git -C "$ROOT" fetch origin refs/pull/142/head
test "$(git -C "$ROOT" rev-parse FETCH_HEAD)" = "$EXPECTED"
git -C "$ROOT" worktree add --detach "$WT" "$EXPECTED" >/dev/null

echo "===== 2. ONE OFFLINE TEST GATE ====="
(
  cd "$WT"
  "$ROOT/.venv/bin/python" -B -m unittest discover -s tests/safe \
    -p 'test_free_odds_failure_isolation.py' -v
  bash -n scripts/magicscore_free_odds_cycle.sh
)
echo "ODDS_TEST_GATE=PASS"

echo "===== 3. COMPATIBILITY PRECHECK ====="
git -C "$WT" show "$BASE:scripts/magicscore_free_odds_cycle.sh" > "$TMP/base"
git -C "$WT" show "$EXPECTED:scripts/magicscore_free_odds_cycle.sh" > "$TMP/new"
cp -p "$TARGET" "$TMP/old"
git merge-file -p "$TMP/old" "$TMP/base" "$TMP/new" > "$TMP/staged" || {
  echo "ODDS_PRECHECK=REFUSED overlapping local changes; no writes" >&2
  exit 3
}
bash -n "$TMP/staged"
grep -q 'run_source propline_extended' "$TMP/staged"
grep -q 'failed=1' "$TMP/staged"
echo "ODDS_PRECHECK=PASS"

echo "===== 4. ATOMIC INSTALL (TIMER CONTINUES) ====="
exec 9>"$ROOT/logs/magicscore_free_odds.lock"
flock -w 45 9 || { echo "ODDS_INSTALL=DEFERRED busy lock"; exit 5; }
cmp -s "$TMP/old" "$TARGET" || {
  echo "ODDS_INSTALL=REFUSED concurrent source change" >&2
  exit 3
}
install -m 0755 "$TMP/staged" "$ROOT/scripts/.magicscore-free-odds.new.$$"
MODIFIED=1
mv -f "$ROOT/scripts/.magicscore-free-odds.new.$$" "$TARGET"
bash -n "$TARGET"
MODIFIED=0
echo "ODDS_FIX=INSTALLED TIMER=UNCHANGED QUOTAS=UNCHANGED VPS=UNTOUCHED"
