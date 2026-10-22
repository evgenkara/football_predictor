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
ORIGINAL_PRESENT=0
cleanup() {
  rc=$?
  trap - EXIT
  if ((rc != 0 && MODIFIED)); then
    if ((ORIGINAL_PRESENT)); then
      cp -p "$TMP/old" "$TARGET" || :
      echo "ODDS ROLLBACK=ORIGINAL_RESTORED" >&2
    else
      # The runtime file was missing at entry, restore that exact state.
      rm -f "$TARGET" || :
      echo "ODDS ROLLBACK=NEW_FILE_REMOVED" >&2
    fi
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
# Resolve the script from systemd's effective ExecStart, not a brittle
# assumption about whether bash lives at /bin/bash or /usr/bin/bash.
# Only an exact Magicscore filename under a known football_predictor
# worktree can be installed; never overwrite an unknown runtime command.
test "$(systemctl show magicscore-free-odds.service -p LoadState --value)" = loaded || {
  echo "ODDS_PRECHECK=REFUSED free-odds systemd unit not loaded" >&2
  exit 3
}
UNIT_EXEC="$(systemctl show magicscore-free-odds.service -p ExecStart --value)"
UNIT_TARGET="$("$ROOT/.venv/bin/python" - "$UNIT_EXEC" <<'PY'
import re
import sys
actual = sys.argv[1]
pattern = (
    r"(?<![a-zA-Z0-9_/])"
    r"(/data/projects/football_predictor(?:_[A-Za-z0-9_-]+)?"
    r"/scripts/magicscore_free_odds_cycle\\.sh)"
    r"(?![a-zA-Z0-9_/])"
)
found = set(re.findall(pattern, actual))
if len(found) != 1:
    raise SystemExit(3)
print(found.pop())
PY
)" || {
  echo "ODDS_PRECHECK=REFUSED effective unit does not reference an approved Magicscore free-odds script" >&2
  echo "SYSTEMD_SCRIPT_PATH: unavailable or nonstandard; no files changed" >&2
  exit 3
}
TARGET="$UNIT_TARGET"
test -d "$(dirname "$TARGET")" || {
  echo "ODDS_PRECHECK=REFUSED unit script directory is missing" >&2
  exit 3
}
echo "ODDS_SYSTEMD_TARGET=$TARGET"
if [[ -L "$TARGET" ]]; then
  echo "ODDS_PRECHECK=REFUSED symlink runtime source" >&2
  exit 3
elif [[ -f "$TARGET" ]]; then
  ORIGINAL_PRESENT=1
  cp -p "$TARGET" "$TMP/old"
  git merge-file -p "$TMP/old" "$TMP/base" "$TMP/new" > "$TMP/staged" || {
    echo "ODDS_PRECHECK=REFUSED overlapping local changes; no writes" >&2
    exit 3
  }
  echo "ODDS_RUNTIME_SOURCE=PRESENT compatible three-way merge"
elif [[ ! -e "$TARGET" ]]; then
  # An absent runtime file is the precise failure being repaired. Use the
  # pinned source, not a guessed checkout, and keep rollback deletion safe.
  cp -p "$TMP/new" "$TMP/staged"
  echo "ODDS_RUNTIME_SOURCE=MISSING restored from pinned PR"
else
  echo "ODDS_PRECHECK=REFUSED runtime path is not a regular file" >&2
  exit 3
fi
bash -n "$TMP/staged"
grep -q 'run_source propline_extended' "$TMP/staged"
grep -q 'failed=1' "$TMP/staged"
echo "ODDS_PRECHECK=PASS"

echo "===== 4. ATOMIC INSTALL (TIMER CONTINUES) ====="
exec 9>"$ROOT/logs/magicscore_free_odds.lock"
flock -w 45 9 || { echo "ODDS_INSTALL=DEFERRED busy lock"; exit 5; }
if ((ORIGINAL_PRESENT)); then
  cmp -s "$TMP/old" "$TARGET" || {
    echo "ODDS_INSTALL=REFUSED concurrent source change" >&2
    exit 3
  }
elif [[ -e "$TARGET" || -L "$TARGET" ]]; then
  echo "ODDS_INSTALL=REFUSED source appeared during installation" >&2
  exit 3
fi
TMP_TARGET="$ROOT/scripts/.magicscore-free-odds.new.$"
install -m 0755 "$TMP/staged" "$TMP_TARGET"
if ((ORIGINAL_PRESENT)); then
  MODIFIED=1
  mv -f "$TMP_TARGET" "$TARGET"
else
  # Hard-link creation is atomic and refuses to overwrite any file that
  # appeared after the missing-target precheck.
  ln "$TMP_TARGET" "$TARGET" || {
    rm -f "$TMP_TARGET"
    echo "ODDS_INSTALL=REFUSED runtime file appeared concurrently" >&2
    exit 3
  }
  MODIFIED=1
  rm -f "$TMP_TARGET"
fi
bash -n "$TARGET"
MODIFIED=0
echo "ODDS_FIX=INSTALLED TIMER=UNCHANGED QUOTAS=UNCHANGED VPS=UNTOUCHED"
