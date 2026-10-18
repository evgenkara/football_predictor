#!/usr/bin/env bash
# Install one tested quota fix into BOTH active local source trees.
# Never reset/reset --hard/checkout the operator's dirty collector trees.
set -Eeuo pipefail

SOURCE=${MAGICSCORE_SOURCE_ROOT:-/data/projects/football_predictor}
ARCHIVE=${MAGICSCORE_ARCHIVE_ROOT:-/data/projects/football_predictor_full_archive}
PY=${MAGICSCORE_PYTHON:-$SOURCE/.venv/bin/python}
BASE=56e056a3304aa40ac1e2c2f2b57cfe2f1cc9ca03
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
HEAD=$(git -C "$HERE" rev-parse HEAD)
UNIT=magicscore-full-archive@api_football.service
TMP=$(mktemp -d)
RESTORE=0

cleanup() {
  rc=$?
  if ((rc != 0 && RESTORE)); then
    echo "INSTALL ERROR: restoring backed-up source files"
    cp -p "$TMP/root-quota.py" "$SOURCE/data_collector/api_football/quota.py" || :
    rm -f "$SOURCE/data_collector/api_football/paid_quota_policy.py" || :
    cp -p "$TMP/archive-quota.py" "$ARCHIVE/data_collector/api_football/quota.py" || :
    rm -f "$ARCHIVE/data_collector/api_football/paid_quota_policy.py" || :
    cp -p "$TMP/archive-budget.py" "$ARCHIVE/provider_data/archive_budget.py" || :
    cp -p "$TMP/archive-runner.py" "$ARCHIVE/provider_data/archive_runner.py" || :
    if systemctl is-active --quiet "$UNIT"; then
      sudo systemctl restart "$UNIT" || :
    fi
  fi
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT

test -f "$SOURCE/.env"
test -L "$HERE/.env"
test -x "$PY"
test -d "$ARCHIVE/.git" -o -f "$ARCHIVE/.git"
test "$(git -C "$HERE" merge-base "$BASE" "$HEAD")" = "$BASE"

echo "===== TEST: PAID CAREER BUDGET + LIVE REGRESSIONS ====="
cd "$HERE"
"$PY" -B manage.py test \
  provider_data.test_player_career_quota_reserve \
  provider_data.test_player_center_v2 \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_shared_archive_preserves_unused_match_center_and_provider_safety \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_archive_cannot_steal_odds_headroom_that_match_center_needs \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_paid_api_plan_requires_verified_status_to_upgrade_shared_ledger \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_paid_status_verification_works_inside_old_live_reserve \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_shared_archive_live_job_cannot_spend_match_center_reserve \
  provider_data.test_active_player_career_priority \
  --noinput

echo "===== PRECHECK: NONDESTRUCTIVE PATCHES ====="
git -C "$HERE" diff "$BASE" "$HEAD" -- data_collector/api_football/quota.py data_collector/api_football/paid_quota_policy.py > "$TMP/quota.diff"
git -C "$HERE" diff "$BASE" "$HEAD" -- provider_data/archive_budget.py provider_data/archive_runner.py > "$TMP/archive.diff"
test -s "$TMP/quota.diff"
test -s "$TMP/archive.diff"

test ! -e "$SOURCE/data_collector/api_football/paid_quota_policy.py"
test ! -e "$ARCHIVE/data_collector/api_football/paid_quota_policy.py"
git -C "$SOURCE" apply --check "$TMP/quota.diff"
git -C "$ARCHIVE" apply --check "$TMP/quota.diff"
git -C "$ARCHIVE" apply --check "$TMP/archive.diff"

cp -p "$SOURCE/data_collector/api_football/quota.py" "$TMP/root-quota.py"
cp -p "$ARCHIVE/data_collector/api_football/quota.py" "$TMP/archive-quota.py"
cp -p "$ARCHIVE/provider_data/archive_budget.py" "$TMP/archive-budget.py"
cp -p "$ARCHIVE/provider_data/archive_runner.py" "$TMP/archive-runner.py"
RESTORE=1

echo "===== INSTALL: CODE ONLY; NO HTTP/QUOTA/BUDGET STATE WRITES ====="
git -C "$SOURCE" apply "$TMP/quota.diff"
git -C "$ARCHIVE" apply "$TMP/quota.diff"
git -C "$ARCHIVE" apply "$TMP/archive.diff"

# Syntax check in active workers, without importing Django or using an API key.
"$PY" -B -m py_compile \
  "$SOURCE/data_collector/api_football/quota.py" \
  "$SOURCE/data_collector/api_football/paid_quota_policy.py" \
  "$ARCHIVE/data_collector/api_football/quota.py" \
  "$ARCHIVE/data_collector/api_football/paid_quota_policy.py" \
  "$ARCHIVE/provider_data/archive_budget.py" \
  "$ARCHIVE/provider_data/archive_runner.py"

if systemctl is-active --quiet "$UNIT"; then
  sudo systemctl restart "$UNIT"
  systemctl is-active --quiet "$UNIT"
fi

RESTORE=0
echo "LIVE 10000 + CALENDAR 4000 + PLAYER 48000 + RESEARCH 6300: INSTALLED"
echo "LIVE/M20/ODDS RESERVES: PRESERVED"
echo "EFFECTIVE AFTER NEXT VERIFIED PAID QUOTA BASELINE"
