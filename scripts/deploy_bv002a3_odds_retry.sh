#!/usr/bin/env bash
# Install reviewed assets only. Activation is a separate operator action.
set -euo pipefail
MODE=dry-run
case "${1:-}" in
    '') ;;
    --apply) MODE=apply ;;
    *) echo "Usage: $0 [--apply]" >&2; exit 2 ;;
esac
[[ $# -le 1 ]] || exit 2
PROJECT=/data/projects/football_predictor
REQUIRED=0c64e2f039ee3ea684eaa4a11c36ae4a686e9d22
UNITS=(football-api-unattended.service football-api-odds-retry.service football-api-odds-retry.timer)
fail() { echo "BLOCKED: $*" >&2; exit 1; }
echo "MODE: $MODE"
[[ -d "$PROJECT/.git" ]] || fail "Production checkout missing"
[[ "$(git -C "$PROJECT" rev-parse --show-toplevel)" == "$PROJECT" ]] || fail "Wrong repository path"
[[ "$(realpath "${BASH_SOURCE[0]}")" == "$PROJECT/scripts/deploy_bv002a3_odds_retry.sh" ]] || fail "Run the integrated helper from production main"
[[ "$(git -C "$PROJECT" branch --show-current)" == main ]] || fail "Production branch must be main"
git -C "$PROJECT" status --short
[[ -z "$(git -C "$PROJECT" status --porcelain --untracked-files=all)" ]] || fail "Production worktree must be clean"
git -C "$PROJECT" cat-file -e "$REQUIRED^{commit}" || fail "Required source commit unavailable; operator must transfer reviewed commits first"
git -C "$PROJECT" diff --exit-code "$REQUIRED" HEAD -- \
    data_collector/api_football/prospective.py \
    data_collector/management/commands/_prospective_context.py || fail "BV-002A1 runtime code does not match reviewed source"
for file in scripts/api_football_odds_retry.sh scripts/api_football_unattended.sh; do
    [[ -x "$PROJECT/$file" ]] || fail "Missing executable: $file"
    bash -n "$PROJECT/$file"
done
echo "Code transfer is manual: BV-002A1 plus BV-002A3 only; no Git mutations by this helper."
echo "Historical reserve must be 900 (temporary); odds budget 450 / reserve 400."
echo "REVIEW: integrated deployment script changes"
git -C "$PROJECT" log -1 -p -- scripts/api_football_unattended.sh scripts/api_football_odds_retry.sh
systemctl show football-api-unattended.service football-api-unattended.timer \
    football-api-odds-retry.service football-api-odds-retry.timer \
    -p Id -p LoadState -p ActiveState -p SubState -p NextElapseUSecRealtime
for unit in "${UNITS[@]}"; do
    source="$PROJECT/deploy/systemd/$unit"
    [[ -f "$source" ]] || fail "Missing asset: $unit"
    echo "PLAN: install -m 0644 $source /etc/systemd/system/$unit"
    if [[ -e "/etc/systemd/system/$unit" ]]; then
        diff -u "/etc/systemd/system/$unit" "$source" || [[ $? == 1 ]]
    else
        cat "$source"
    fi
done
systemd-analyze verify "${UNITS[@]/#/$PROJECT/deploy/systemd/}"
[[ "$MODE" == apply ]] || { echo "DRY RUN: no files changed; no activation."; exit 0; }
# Operator must first suspend timer firing and any legacy cron invocations.
for unit in football-api-unattended.timer football-api-unattended.service \
    football-api-odds-retry.timer football-api-odds-retry.service; do
    state=$(systemctl show "$unit" -p ActiveState --value)
    [[ "$state" == inactive || "$state" == failed ]] || fail "$unit must be inactive before installation"
done
exec 9>/tmp/football_api_football.lock
flock -n 9 || fail "Collector lock held; retry installation after completion"
BACKUP=$(mktemp -d /var/tmp/bv002a3-units.XXXXXXXX)
echo "Unit backup: $BACKUP"
git -C "$PROJECT" rev-parse HEAD > "$BACKUP/integrated-head.txt"
for unit in "${UNITS[@]}"; do
    if [[ -e "/etc/systemd/system/$unit" ]]; then
        cp -a "/etc/systemd/system/$unit" "$BACKUP/$unit"
    else
        touch "$BACKUP/$unit.absent"
    fi
done
for unit in "${UNITS[@]}"; do
    sudo install -o root -g root -m 0644 "$PROJECT/deploy/systemd/$unit" "/etc/systemd/system/$unit"
done
echo "Assets installed only. No daemon reload, service start, or timer activation performed."
echo "Operator must follow docs/value/odds_retry_deployment_bv002a3.md to activate or roll back."
