#!/usr/bin/env bash
# One bounded T24 OOM repair. One offline test gate, one real smoke, no timer
# reactivation on failure; no provider HTTP from the installer preflight.
set -Eeuo pipefail
umask 077
ROOT=/data/projects/football_predictor
SOURCE="$ROOT/data_collector/api_football/prospective.py"
CMD="$ROOT/data_collector/management/commands/collect_api_football_odds.py"
SCRIPT=/etc/magicscore/api-football-t24-odds.sh
UNIT=/etc/systemd/system/magicscore-t24-odds.service
SERVICE=magicscore-t24-odds.service
TIMER=magicscore-t24-odds.timer
BASE=0e3c4749af1b7b88a8b2d17496e78594a467df29
PREVIOUS=dec5f019d81f1929c7482b1b0e490e44d76b3b09
EXPECTED="${MAGICSCORE_T24_OOM_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ ]] || { echo "T24_REPAIR=REFUSED missing pin"; exit 2; }
cd "$ROOT"

# Stop the already-failing timer immediately. No effect on Match Center,
# other odds timers or career collection.
sudo systemctl disable --now "$TIMER"
echo "T24_TIMER=PAUSED_TO_PREVENT_REPEAT_OOM"
TMP="$(mktemp -d /tmp/magicscore-t24-oom.XXXXXXXX)"
WT="$TMP/wt"
APPLIED=0
finish() {
    rc=$?
    trap - EXIT
    if ((rc != 0 && APPLIED)); then
        sudo systemctl disable --now "$TIMER" >/dev/null 2>&1 || :
        cp -p "$TMP/original.py" "$SOURCE" || :
        cp -p "$TMP/original.cmd.py" "$CMD" || :
        sudo cp -p "$TMP/original.t24.sh" "$SCRIPT" || :
        sudo cp -p "$TMP/original.service" "$UNIT" || :
        sudo systemctl daemon-reload || :
        echo "T24_REPAIR=ROLLBACK_COMPLETE TIMER=DISABLED" >&2
    fi
    if [[ -d "$WT" ]]; then
        git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :
    fi
    rm -rf "$TMP"
    exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT TERM

echo "===== 1. VERIFY PR #143 EXACT COMMIT ====="
git fetch origin refs/pull/143/head
test "$(git rev-parse FETCH_HEAD)" = "$EXPECTED"
git worktree add --detach "$WT" "$EXPECTED" >/dev/null
if [[ -e "$WT/.env" || -L "$WT/.env" ]]; then
    echo "T24_REPAIR=REFUSED worktree env path already occupied" >&2
    exit 3
fi
ln -s "$ROOT/.env" "$WT/.env"

echo "===== 2. ONE OFFLINE TEST GATE ====="
(
    cd "$WT"
    "$ROOT/.venv/bin/python" -B -m unittest discover -s tests/safe \
      -p test_t24_odds_activation.py -v
    "$ROOT/.venv/bin/python" -B manage.py test \
      data_collector.tests.test_api_football_prospective \
      --noinput --verbosity 1
    bash -n scripts/repair_t24_odds_oom.sh
    bash -n scripts/magicscore_api_football_t24_odds.sh
)
echo "T24_TEST_GATE=PASS"

echo "===== 3. OFFLINE SOURCE/UNIT COMPATIBILITY ====="
test -w "$SOURCE" && test -w "$CMD" && test -f "$ROOT/.env"
test "$(systemctl show "$SERVICE" -p LoadState --value --no-pager)" = loaded
test "$(systemctl show "$TIMER" -p ActiveState --value --no-pager)" = inactive
test -f "$SCRIPT"
test -f "$UNIT"
git -C "$WT" show "$BASE:data_collector/api_football/prospective.py" > "$TMP/base.py"
git -C "$WT" show "$EXPECTED:data_collector/api_football/prospective.py" > "$TMP/target.py"
cp -p "$SOURCE" "$TMP/original.py"
git -C "$WT" show "$BASE:data_collector/management/commands/collect_api_football_odds.py" > "$TMP/base.cmd.py"
git -C "$WT" show "$EXPECTED:data_collector/management/commands/collect_api_football_odds.py" > "$TMP/target.cmd.py"
cp -p "$CMD" "$TMP/original.cmd.py"
if ! git merge-file -p "$TMP/original.cmd.py" "$TMP/base.cmd.py" "$TMP/target.cmd.py" > "$TMP/merged.cmd.py"; then
    echo "T24_REPAIR=REFUSED overlapping command edits" >&2
    exit 3
fi
"$ROOT/.venv/bin/python" -B - "$TMP/merged.cmd.py" <<'PY'
import ast, pathlib, sys
source = pathlib.Path(sys.argv[1]).read_text()
ast.parse(source)
assert "'--skip-research-archive'" in source
assert "ODDS_MICROSTRUCTURE_ARCHIVE=DEFERRED_FOR_SCHEDULED_CAPTURE" in source
print("T24_NO_RESEARCH_REPLAY=PASS")
PY
# Preserve local uncommitted code without mixing in stale .py modules:
# overlapping edits or syntax errors abort before any runtime file write.
if ! git merge-file -p "$TMP/original.py" "$TMP/base.py" "$TMP/target.py" > "$TMP/merged.py"; then
    echo "T24_REPAIR=REFUSED overlapping collector edits" >&2
    exit 3
fi
"$ROOT/.venv/bin/python" -B - "$TMP/merged.py" <<'PY'
import ast, pathlib, sys
source = pathlib.Path(sys.argv[1]).read_text()
ast.parse(source)
assert "iterator(chunk_size=256)" in source
assert '"match__start_timestamp"' in source
assert '"match__season_id"' in source
print("T24_SPARSE_QUERY=PASS")
PY
git -C "$WT" show "$PREVIOUS:deploy/systemd/magicscore-t24-odds.service" > "$TMP/previous.service"
git -C "$WT" show "$PREVIOUS:scripts/magicscore_api_football_t24_odds.sh" > "$TMP/previous.t24.sh"
sudo cp -p "$UNIT" "$TMP/original.service"
sudo cp -p "$SCRIPT" "$TMP/original.t24.sh"
sudo cmp -s "$TMP/previous.service" "$UNIT" || {
    echo "T24_REPAIR=REFUSED installed unit differs from known PR #143 baseline" >&2
    exit 3
}
sudo cmp -s "$TMP/previous.t24.sh" "$SCRIPT" || {
    echo "T24_REPAIR=REFUSED installed capture script differs from PR #143 baseline" >&2
    exit 3
}
# Existing legacy file remains immutable; the new periodic run omits the
# unbounded --run-log full-history replay, retaining ODDS_RUN_JSON in journal.
if grep -Eq '^[[:space:]]*--run-log([[:space:]]|$)' "$WT/scripts/magicscore_api_football_t24_odds.sh"; then
    echo "T24_REPAIR=REFUSED new collector still loads accumulated JSONL" >&2
    exit 3
fi
grep -Fq -- '--skip-research-archive' "$WT/scripts/magicscore_api_football_t24_odds.sh" || {
    echo "T24_REPAIR=REFUSED scheduled optional research replay is not disabled" >&2
    exit 3
}
grep -Fxq 'MemoryMax=2000M' "$WT/deploy/systemd/magicscore-t24-odds.service"
grep -Fxq 'MemorySwapMax=0' "$WT/deploy/systemd/magicscore-t24-odds.service"
test "$(sudo sha256sum "$UNIT" | awk '{print $1}')" = \
     "$(sha256sum "$TMP/original.service" | awk '{print $1}')"
echo "T24_REPAIR_PREFLIGHT=PASS"

echo "===== 4. APPLY SPARSE QUERY + CONSTRAINED 2G SYSTEMD MEMORY ====="
APPLIED=1
install -m 0644 "$TMP/merged.py" "$SOURCE.new.$BASHPID"
mv -f "$SOURCE.new.$BASHPID" "$SOURCE"
install -m 0644 "$TMP/merged.cmd.py" "$CMD.new.$BASHPID"
mv -f "$CMD.new.$BASHPID" "$CMD"
sudo install -m 0755 "$WT/scripts/magicscore_api_football_t24_odds.sh" "$SCRIPT"
sudo install -m 0644 "$WT/deploy/systemd/magicscore-t24-odds.service" "$UNIT"
sudo systemctl daemon-reload
test "$(systemctl show "$SERVICE" -p MemoryMax --value --no-pager)" = 2097152000
test "$(systemctl show "$SERVICE" -p MemorySwapMax --value --no-pager)" = 0
echo "T24_SPARSE_CODE=INSTALLED LEGACY_JSONL_REPLAY=DISABLED RESEARCH_REPLAY=DEFERRED MEMORY_HARD_LIMIT=2000M SWAP=0"

echo "===== 5. ONE REAL T24 CYCLE (AT MOST 12 PAID HTTP) ====="
# Previous memory kills may have exhausted systemd's start-rate counter.
sudo systemctl reset-failed "$SERVICE"
if ! sudo systemctl start "$SERVICE"; then
    journalctl -u "$SERVICE" -n 45 --no-pager -o cat || :
    echo "T24_SMOKE=FAILED; rolling back; timer stays disabled" >&2
    exit 5
fi
systemctl show "$SERVICE" \
   -p Result -p MemoryPeak -p MemoryMax -p MemorySwapMax --no-pager
journalctl -u "$SERVICE" -n 65 --no-pager -o cat || :
echo "T24_SMOKE=PASS"

sudo systemctl enable --now "$TIMER"
test "$(systemctl show "$TIMER" -p ActiveState --value --no-pager)" = active
APPLIED=0
echo "T24_OOM_REPAIR=INSTALLED TIMER=ACTIVE LIVE=UNTOUCHED CAREER=UNTOUCHED VPS=UNTOUCHED"
