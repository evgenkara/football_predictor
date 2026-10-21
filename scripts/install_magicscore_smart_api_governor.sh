#!/usr/bin/env bash
# One offline Django gate -> exact patch to both live source trees -> rollback.
set -Eeuo pipefail
umask 077
ROOT=/data/projects/football_predictor
ARCH=/data/projects/football_predictor_full_archive
PY="$ROOT/.venv/bin/python"
TIMER=magicscore-match-center-sync.timer
SERVICE=magicscore-match-center-sync.service
ARCH_SERVICE=magicscore-full-archive@api_football.service
BASE=a4b2c79e21f210d36618445bd9e882a97fbab773
REF=refs/pull/138/head
EXPECTED="${MAGICSCORE_SMART_EXPECTED_SHA:-}"
test -n "$EXPECTED" || { echo "Set MAGICSCORE_SMART_EXPECTED_SHA" >&2; exit 2; }
test -x "$PY" && test -f "$ROOT/.env" && test -f "$ARCH/provider_data/archive_budget.py"
TMP=$(mktemp -d /tmp/magicscore-smart.XXXXXXXX)
WT="$TMP/wt"
MODIFIED=0
TIMER_CHANGED=0
CUTOVER_STARTED=0
ARCH_ACTIVE=0
if systemctl is-active --quiet "$ARCH_SERVICE"; then ARCH_ACTIVE=1; fi

cleanup() {
  rc=$?
  trap - EXIT
  if ((rc != 0 && CUTOVER_STARTED)); then
    echo "ROLLBACK: restoring collector and archive source" >&2
    if ((MODIFIED)); then
      cp -p "$TMP/backup/root_quota" "$ROOT/data_collector/api_football/quota.py" || :
      cp -p "$TMP/backup/root_live" "$ROOT/data_collector/api_football/live_all_service.py" || :
      cp -p "$TMP/backup/root_paid" "$ROOT/data_collector/api_football/paid_quota_policy.py" || :
      cp -p "$TMP/backup/root_wrapper" "$ROOT/scripts/magicscore_match_center_sync.sh" || :
      cp -p "$TMP/backup/archive_quota" "$ARCH/data_collector/api_football/quota.py" || :
      cp -p "$TMP/backup/archive_paid" "$ARCH/data_collector/api_football/paid_quota_policy.py" || :
      cp -p "$TMP/backup/archive_budget" "$ARCH/provider_data/archive_budget.py" || :
      cp -p "$TMP/backup/archive_runner" "$ARCH/provider_data/archive_runner.py" || :
    fi
    if ((TIMER_CHANGED)); then
      sudo cp -p "$TMP/backup/timer" "/etc/systemd/system/$TIMER" || :
      if test -f "$TMP/backup/dropin"; then
        sudo cp -p "$TMP/backup/dropin" "/etc/systemd/system/$TIMER.d/70-live-calendar.conf" || :
      else
        sudo rm -f "/etc/systemd/system/$TIMER.d/70-live-calendar.conf" || :
      fi
    fi
    sudo systemctl daemon-reload || :
    if ((ARCH_ACTIVE)); then sudo systemctl start "$ARCH_SERVICE" || :; fi
    sudo systemctl restart "$TIMER" || :
  elif ((rc != 0)); then
    echo "PRECHECK_FAILED: collectors, units, and quota ledger unchanged" >&2
  fi
  if test -d "$WT"; then git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :; fi
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT

echo "===== 1. PIN EXACT PR ====="
git -C "$ROOT" fetch origin "$REF"
HEAD=$(git -C "$ROOT" rev-parse FETCH_HEAD)
test "$HEAD" = "$EXPECTED" || { echo "PR HEAD CHANGED: $HEAD" >&2; exit 3; }
git -C "$ROOT" merge-base --is-ancestor "$BASE" "$HEAD"
git -C "$ROOT" worktree add --detach "$WT" "$HEAD" >/dev/null
ln -s "$ROOT/.env" "$WT/.env"

echo "===== 2. ONE OFFLINE DJANGO GATE ====="
(cd "$WT"; "$PY" -B manage.py test \
  provider_data.test_player_career_quota_reserve \
  data_collector.tests.test_live_detail_fairness \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_shared_archive_preserves_unused_match_center_and_provider_safety \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_archive_cannot_steal_odds_headroom_that_match_center_needs \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_paid_api_plan_requires_verified_status_to_upgrade_shared_ledger \
  provider_data.test_complete_provider_archive.CompleteArchiveTests.test_shared_archive_live_job_cannot_spend_match_center_reserve \
  --noinput)
echo "TEST_GATE=PASS"

echo "===== 3. SAFE RECONCILIATION OF BOTH LOCAL SOURCE TREES ====="
# Three-way stage against pinned GitHub base; one known PR136 LIVE override
# is replaced in the staged copy only. Unknown conflicts fail before cutover.
"$PY" -B "$WT/scripts/magicscore_smart_merge_stage.py" stage \
  --root "$ROOT" --archive "$ARCH" --output "$TMP/stage" \
  --worktree "$WT" --base "$BASE" --head "$HEAD"
bash -n "$TMP/stage/root/scripts/magicscore_match_center_sync.sh"
systemd-analyze calendar '*-*-* *:00/2:00' >/dev/null
echo "STAGE_PREFLIGHT=PASS"

mkdir "$TMP/backup"
cp -p "$ROOT/data_collector/api_football/quota.py" "$TMP/backup/root_quota"
cp -p "$ROOT/data_collector/api_football/live_all_service.py" "$TMP/backup/root_live"
cp -p "$ROOT/data_collector/api_football/paid_quota_policy.py" "$TMP/backup/root_paid"
cp -p "$ROOT/scripts/magicscore_match_center_sync.sh" "$TMP/backup/root_wrapper"
cp -p "$ARCH/data_collector/api_football/quota.py" "$TMP/backup/archive_quota"
cp -p "$ARCH/data_collector/api_football/paid_quota_policy.py" "$TMP/backup/archive_paid"
cp -p "$ARCH/provider_data/archive_budget.py" "$TMP/backup/archive_budget"
cp -p "$ARCH/provider_data/archive_runner.py" "$TMP/backup/archive_runner"
sudo cp -p "/etc/systemd/system/$TIMER" "$TMP/backup/timer"
if test -f "/etc/systemd/system/$TIMER.d/70-live-calendar.conf"; then
  sudo cp -p "/etc/systemd/system/$TIMER.d/70-live-calendar.conf" "$TMP/backup/dropin"
fi

echo "===== 4. SAFE LOCAL CUTOVER ====="
CUTOVER_STARTED=1
sudo systemctl stop "$TIMER"
sudo systemctl stop "$SERVICE"
if ((ARCH_ACTIVE)); then sudo systemctl stop "$ARCH_SERVICE"; fi
# Catch concurrent source modifications after preflight and BEFORE writes.
"$PY" -B "$WT/scripts/magicscore_smart_merge_stage.py" verify \
  --root "$ROOT" --archive "$ARCH" --output "$TMP/stage"
MODIFIED=1
cp -p "$TMP/stage/root/data_collector/api_football/quota.py" \
  "$ROOT/data_collector/api_football/quota.py"
cp -p "$TMP/stage/root/data_collector/api_football/paid_quota_policy.py" \
  "$ROOT/data_collector/api_football/paid_quota_policy.py"
cp -p "$TMP/stage/root/data_collector/api_football/live_all_service.py" \
  "$ROOT/data_collector/api_football/live_all_service.py"
cp -p "$TMP/stage/root/scripts/magicscore_match_center_sync.sh" \
  "$ROOT/scripts/magicscore_match_center_sync.sh"
cp -p "$TMP/stage/archive/data_collector/api_football/quota.py" \
  "$ARCH/data_collector/api_football/quota.py"
cp -p "$TMP/stage/archive/data_collector/api_football/paid_quota_policy.py" \
  "$ARCH/data_collector/api_football/paid_quota_policy.py"
cp -p "$TMP/stage/archive/provider_data/archive_budget.py" \
  "$ARCH/provider_data/archive_budget.py"
cp -p "$TMP/stage/archive/provider_data/archive_runner.py" \
  "$ARCH/provider_data/archive_runner.py"
"$PY" -B -m py_compile \
  "$ROOT/data_collector/api_football/quota.py" \
  "$ROOT/data_collector/api_football/live_all_service.py" \
  "$ARCH/data_collector/api_football/quota.py" \
  "$ARCH/provider_data/archive_budget.py" \
  "$ARCH/provider_data/archive_runner.py"
bash -n "$ROOT/scripts/magicscore_match_center_sync.sh"
TIMER_CHANGED=1
sudo install -m 0644 "$WT/deploy/systemd/magicscore-match-center-sync.timer" "/etc/systemd/system/$TIMER"
sudo install -m 0644 -D "$WT/deploy/systemd/magicscore-match-center-sync.timer.d/70-live-calendar.conf" "/etc/systemd/system/$TIMER.d/70-live-calendar.conf"
sudo systemctl daemon-reload
if ((ARCH_ACTIVE)); then sudo systemctl start "$ARCH_SERVICE"; fi
sudo systemctl restart "$TIMER"
systemctl is-active --quiet "$TIMER"
test "$(systemctl show "$TIMER" -p SubState --value)" = running
NEXT=$(systemctl show "$TIMER" -p NextElapseUSecRealtime --value)
test -n "$NEXT" || { echo "TIMING ERROR: NEXT is empty" >&2; exit 4; }
echo "===== 5. ONE LIVE SERVICE CYCLE ====="
sudo systemctl start "$SERVICE"
test "$(systemctl show "$SERVICE" -p Result --value)" = success
sudo journalctl -u "$SERVICE" -n 150 --no-pager | \
  grep -E 'SMART LIVE PLAN:|LIVE CAPACITY:|LIVE ALL RESULT:|LIVE ALL: quota pause:' | tail -16 || :
echo "TIMER_NEXT=$NEXT"
echo "SMART GOVERNOR=INSTALLED QUOTA_LEDGER=UNCHANGED VPS=UNTOUCHED"
