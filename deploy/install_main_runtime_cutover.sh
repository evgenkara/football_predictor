#!/usr/bin/env bash
set -Eeuo pipefail

ROOT=/data/projects/football_predictor
REQUIRED_COMMIT=75b0cc9c125d6d5aa29472c971c0f71b247bd8ce
BACKUP_ROOT=/var/backups/magicscore-main-runtime-cutover
LOCK=/run/lock/magicscore-main-runtime-cutover.lock
MODE="${1:---check}"
ROLLBACK_DIR="${2:-}"

SYSTEM_TIMERS=(
  magicscore-full-product-sync.timer
  magicscore-nonodds-sources.timer
  magicscore-free-odds.timer
  magicscore-provider-details-normalize.timer
  magicscore-provider-product-sync.timer
  magicscore-provider-daily-report.timer
  magicscore-pfl-coverage.timer
  magicscore-pro-set-pieces.timer
  magicscore-bsd-m1-offline-backfill.timer
  magicscore-m1-bsd-history-delivery.timer
  magicscore-m2-fair-offline-normalize.timer
  magicscore-m2-fair-provider-delivery.timer
)

REPLACED_SERVICES=(
  magicscore-full-product-sync.service
  magicscore-nonodds-sources.service
  magicscore-free-odds.service
  magicscore-provider-details-normalize.service
  magicscore-provider-product-sync.service
  magicscore-provider-daily-report.service
  magicscore-pfl-coverage.service
  magicscore-pro-set-pieces.service
  magicscore-bsd-m1-offline-backfill.service
  magicscore-m1-bsd-history-delivery.service
  magicscore-m2-fair-offline-normalize.service
  magicscore-m2-fair-provider-delivery.service
  magicscore-full-archive@api_football.service
  magicscore-full-archive@bsd_football.service
)

DISABLE_SYSTEM_TIMERS=(
  magicscore-provider-staging-v1.timer
  magicscore-odds-shadow-p2.timer
)
DISABLE_USER_TIMERS=(
  magicscore-bsd-targeted-enrichment-v1.timer
  magicscore-candidate-outcome-v2.timer
)

die() { printf 'CUTOVER ERROR: %s\n' "$*" >&2; exit 1; }
note() { printf 'CUTOVER: %s\n' "$*"; }
exists() { systemctl cat "$1" >/dev/null 2>&1; }

require_root() {
  [[ $EUID -eq 0 ]] || die "run with sudo"
  OWNER="${SUDO_USER:-}"
  [[ -n "$OWNER" && "$OWNER" != root ]] || die "SUDO_USER must identify the desktop owner"
  OWNER_UID="$(id -u "$OWNER")"
  USER_RUNTIME="/run/user/$OWNER_UID"
  [[ -S "$USER_RUNTIME/bus" ]] || die "user systemd bus is unavailable: $USER_RUNTIME/bus"
}

userctl() {
  runuser -u "$OWNER" -- env \
    XDG_RUNTIME_DIR="$USER_RUNTIME" \
    DBUS_SESSION_BUS_ADDRESS="unix:path=$USER_RUNTIME/bus" \
    systemctl --user "$@"
}

repo_guard() {
  [[ -d "$ROOT/.git" ]] || die "missing repository: $ROOT"
  [[ "$(git -C "$ROOT" branch --show-current)" == main ]] || die "main checkout is not active"
  git -C "$ROOT" merge-base --is-ancestor "$REQUIRED_COMMIT" HEAD \
    || die "required runtime commit is not present"
  git -C "$ROOT" merge-base --is-ancestor origin/main HEAD \
    || die "local main does not descend from origin/main"
  [[ -z "$(git -C "$ROOT" status --porcelain --untracked-files=no -- . ':(exclude)artifacts/**')" ]] \
    || die "tracked runtime code is dirty"
  [[ -x "$ROOT/.venv/bin/python" ]] || die "missing project venv"
  [[ -r "$ROOT/.env" ]] || die "missing project EnvironmentFile"
  local path
  for path in \
    scripts/magicscore_full_product_from_delivery.sh \
    scripts/magicscore_nonodds_sources_cycle.sh \
    scripts/magicscore_free_odds_from_delivery.sh \
    scripts/magicscore_provider_archive_push.sh \
    scripts/magicscore_bsd_history_auto_push.sh \
    scripts/magicscore_m2_fair_provider_push.sh \
    scripts/pfl_postmatch_coverage_cycle.sh; do
    [[ -r "$ROOT/$path" ]] || die "missing $path"
  done
}

preflight_units() {
  local unit
  for unit in "${REPLACED_SERVICES[@]}"; do
    systemctl cat "$unit" >/dev/null 2>&1 || die "installed unit not found: $unit"
  done
  bash -n \
    "$ROOT/scripts/magicscore_full_product_from_delivery.sh" \
    "$ROOT/scripts/magicscore_nonodds_sources_cycle.sh" \
    "$ROOT/scripts/magicscore_free_odds_from_delivery.sh" \
    "$ROOT/scripts/magicscore_provider_archive_push.sh" \
    "$ROOT/scripts/magicscore_bsd_history_auto_push.sh" \
    "$ROOT/scripts/magicscore_m2_fair_provider_push.sh"
  systemd-analyze verify \
    "$ROOT/deploy/systemd/magicscore-full-product-sync.service" \
    "$ROOT/deploy/systemd/magicscore-full-archive@.service" \
    "$ROOT/deploy/systemd/magicscore-bsd-archive-worker@.service" \
    "$ROOT/deploy/systemd/magicscore-provider-product-sync.service" \
    "$ROOT/deploy/systemd/magicscore-pfl-coverage.service" \
    "$ROOT/deploy/systemd/magicscore-pro-set-pieces.service"
}

assert_timer_window() {
  local unit next now next_epoch
  now="$(date +%s)"
  for unit in "${SYSTEM_TIMERS[@]}"; do
    [[ "$(systemctl is-active "$unit" 2>/dev/null || true)" == active ]] || continue
    next="$(systemctl show "$unit" -p NextElapseUSecRealtime --value 2>/dev/null || true)"
    [[ -n "$next" && "$next" != n/a ]] || continue
    next_epoch="$(date -d "$next" +%s 2>/dev/null || true)"
    [[ -n "$next_epoch" ]] || die "cannot parse next activation for $unit: $next"
    (( next_epoch - now > 120 )) \
      || die "$unit is due within 120 seconds; retry after it finishes"
  done
}

record_state() {
  local scope=$1 unit=$2 enabled active
  if [[ "$scope" == system ]]; then
    enabled="$(systemctl is-enabled "$unit" 2>/dev/null || true)"
    active="$(systemctl is-active "$unit" 2>/dev/null || true)"
  else
    enabled="$(userctl is-enabled "$unit" 2>/dev/null || true)"
    active="$(userctl is-active "$unit" 2>/dev/null || true)"
  fi
  printf '%s\t%s\t%s\t%s\n' "$scope" "$unit" "${enabled:-not-found}" "${active:-inactive}" >>"$STATE_FILE"
}

backup_path() {
  local path=$1
  [[ -e "$path" || -L "$path" ]] || return 0
  cp -a --parents "$path" "$BACKUP_DIR/files"
}

make_backup() {
  local stamp unit path
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_DIR="$BACKUP_ROOT/$stamp"
  [[ ! -e "$BACKUP_DIR" ]] || die "backup already exists: $BACKUP_DIR"
  install -d -m 0700 "$BACKUP_DIR/files"
  STATE_FILE="$BACKUP_DIR/unit-state.tsv"
  : >"$STATE_FILE"

  for unit in "${REPLACED_SERVICES[@]}"; do
    path="/etc/systemd/system/$unit"
    backup_path "$path"
    backup_path "$path.d"
  done
  backup_path /etc/systemd/system/magicscore-full-archive@.service
  backup_path /etc/systemd/system/magicscore-full-archive@.service.d
  backup_path /etc/systemd/system/magicscore-bsd-archive-worker@.service
  backup_path /etc/systemd/system/magicscore-bsd-archive-worker@.service.d

  for unit in "${SYSTEM_TIMERS[@]}" "${DISABLE_SYSTEM_TIMERS[@]}"; do
    backup_path "/etc/systemd/system/$unit"
    backup_path "/etc/systemd/system/timers.target.wants/$unit"
    record_state system "$unit"
  done
  for unit in "${DISABLE_USER_TIMERS[@]}"; do
    backup_path "/home/$OWNER/.config/systemd/user/$unit"
    backup_path "/home/$OWNER/.config/systemd/user/${unit%.timer}.service"
    backup_path "/home/$OWNER/.config/systemd/user/timers.target.wants/$unit"
    record_state user "$unit"
  done
  printf '%s\n' "$ROOT" >"$BACKUP_DIR/project-root"
  git -C "$ROOT" rev-parse HEAD >"$BACKUP_DIR/main-head"
  note "backup=$BACKUP_DIR"
}

write_dropin() {
  local unit=$1 dir target tmp
  dir="/etc/systemd/system/$unit.d"
  target="$dir/zzzzzz-main-runtime-cutover.conf"
  install -d -m 0755 "$dir"
  tmp="$(mktemp)"
  cat >"$tmp"
  install -m 0644 "$tmp" "$target"
  rm -f "$tmp"
  printf '%s\n' "$target" >>"$BACKUP_DIR/created-paths.txt"
}

install_dropins() {
  write_dropin magicscore-full-product-sync.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/bin/bash $ROOT/scripts/magicscore_full_product_from_delivery.sh
EOF
  write_dropin magicscore-nonodds-sources.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/bin/bash $ROOT/scripts/magicscore_nonodds_sources_cycle.sh
EOF
  write_dropin magicscore-free-odds.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/bin/bash $ROOT/scripts/magicscore_free_odds_from_delivery.sh
EOF
  write_dropin magicscore-provider-details-normalize.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/usr/bin/flock -n $ROOT/logs/provider_details_normalize.lock $ROOT/.venv/bin/python -B manage.py sync_full_football_sources --offline-only --apply
EOF
  write_dropin magicscore-provider-product-sync.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/usr/bin/env -u MAGICSCORE_PROVIDER_DELIVERY_SHA MAGICSCORE_PROVIDER_DELIVERY_V1=1 MAGICSCORE_PROVIDER_DELIVERY_WT=$ROOT /usr/bin/bash $ROOT/scripts/magicscore_provider_archive_push.sh
EOF
  write_dropin magicscore-provider-daily-report.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=$ROOT/.venv/bin/python -B manage.py send_collection_telegram_report
EOF
  write_dropin magicscore-pfl-coverage.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/usr/bin/bash $ROOT/scripts/pfl_postmatch_coverage_cycle.sh
EOF
  write_dropin magicscore-pro-set-pieces.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=$ROOT/.venv/bin/python -B manage.py record_pro_set_pieces --output-dir $ROOT/artifacts/pro_set_piece_prospective_v1 --min-hours-ahead 1 --max-hours-ahead 72 --limit 150 --apply
EOF
  write_dropin magicscore-bsd-m1-offline-backfill.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=$ROOT/.venv/bin/python -B manage.py run_bsd_offline_backlog --apply --state-file $ROOT/artifacts/bsd_m1_offline_v1.state.json --batch-size 500 --batches-per-phase 12 --max-seconds 240 --days 365
EOF
  write_dropin magicscore-m1-bsd-history-delivery.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/usr/bin/env -u MAGICSCORE_BSD_M1_DELIVERY_SHA MAGICSCORE_BSD_M1_DELIVERY_ENABLE=1 MAGICSCORE_BSD_M1_DELIVERY_WT=$ROOT /bin/bash $ROOT/scripts/magicscore_bsd_history_auto_push.sh
EOF
  write_dropin magicscore-m2-fair-offline-normalize.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=$ROOT/.venv/bin/python -B manage.py run_m2_fair_offline_normalization --apply --max-seconds 180
Environment=MAGICSCORE_COLLECTOR_ROOT=$ROOT
EOF
  write_dropin magicscore-m2-fair-provider-delivery.service <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=/usr/bin/env -u MAGICSCORE_M2_FAIR_SHA MAGICSCORE_M2_FAIR_ENABLE=1 MAGICSCORE_M2_FAIR_WT=$ROOT /bin/bash $ROOT/scripts/magicscore_m2_fair_provider_push.sh
EOF
  write_dropin 'magicscore-full-archive@api_football.service' <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
ExecStart=$ROOT/.venv/bin/python -B manage.py collect_provider_full_archive --provider api_football --run --apply --max-requests 1000 --request-interval 1.2
EOF
  write_dropin 'magicscore-full-archive@bsd_football.service' <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
Environment=MAGICSCORE_BSD_BACKGROUND_DAILY_MAX=5000
ExecStart=$ROOT/.venv/bin/python -B manage.py collect_provider_full_archive --provider bsd_football --run --apply --max-requests 1000 --request-interval 0.5
EOF
  write_dropin 'magicscore-bsd-archive-worker@.service' <<EOF
[Service]
WorkingDirectory=$ROOT
ExecStart=
Environment=MAGICSCORE_BSD_BACKGROUND_DAILY_MAX=5000
ExecStart=$ROOT/.venv/bin/python -B manage.py collect_provider_full_archive --provider bsd_football --run --apply --max-requests 500 --request-interval 0 --no-auto-seed
EOF
}

stop_target_timers() {
  local unit
  for unit in "${SYSTEM_TIMERS[@]}"; do
    [[ "$(systemctl is-active "$unit" 2>/dev/null || true)" == active ]] || continue
    systemctl stop "$unit"
  done
}

assert_oneshots_idle() {
  local unit state
  for unit in "${REPLACED_SERVICES[@]}"; do
    case "$unit" in
      magicscore-full-archive@api_football.service|magicscore-full-archive@bsd_football.service)
        continue
        ;;
    esac
    state="$(systemctl is-active "$unit" 2>/dev/null || true)"
    [[ "$state" != active && "$state" != activating ]] \
      || die "oneshot became active during cutover: $unit; retry later"
  done
}

restore_timer_state() {
  local file=$1 scope unit enabled active
  while IFS=$'\t' read -r scope unit enabled active; do
    [[ -n "$unit" ]] || continue
    if [[ "$scope" == system ]]; then
      if [[ "$enabled" == enabled || "$enabled" == enabled-runtime || "$enabled" == linked ]]; then
        systemctl enable "$unit" >/dev/null
      else
        systemctl disable "$unit" >/dev/null 2>&1 || true
      fi
      if [[ "$active" == active ]]; then
        systemctl start "$unit"
      else
        systemctl stop "$unit" >/dev/null 2>&1 || true
      fi
    else
      if [[ "$enabled" == enabled || "$enabled" == enabled-runtime || "$enabled" == linked ]]; then
        userctl enable "$unit" >/dev/null
      else
        userctl disable "$unit" >/dev/null 2>&1 || true
      fi
      if [[ "$active" == active ]]; then
        userctl start "$unit"
      else
        userctl stop "$unit" >/dev/null 2>&1 || true
      fi
    fi
  done <"$file"
}

restore_cutover_timers() {
  local wanted unit scope saved enabled active
  for wanted in "${SYSTEM_TIMERS[@]}"; do
    saved="$(awk -F '\t' -v u="$wanted" '$1 == "system" && $2 == u {print; exit}' "$STATE_FILE")"
    [[ -n "$saved" ]] || continue
    IFS=$'\t' read -r scope unit enabled active <<<"$saved"
    if [[ "$enabled" == enabled || "$enabled" == enabled-runtime || "$enabled" == linked ]]; then
      systemctl enable "$unit" >/dev/null
    else
      systemctl disable "$unit" >/dev/null 2>&1 || true
    fi
    if [[ "$active" == active ]]; then
      # This starts only the timer unit; no oneshot service is invoked here.
      systemctl start "$unit"
    fi
  done
}

verify_cutover_timer_state() {
  local wanted saved scope unit enabled active current
  for wanted in "${SYSTEM_TIMERS[@]}"; do
    saved="$(awk -F '\t' -v u="$wanted" '$1 == "system" && $2 == u {print; exit}' "$STATE_FILE")"
    [[ -n "$saved" ]] || continue
    IFS=$'\t' read -r scope unit enabled active <<<"$saved"
    current="$(systemctl is-active "$unit" 2>/dev/null || true)"
    if [[ "$active" == active ]]; then
      [[ "$current" == active ]] || die "timer was not restored: $unit"
    else
      [[ "$current" != active ]] || die "timer unexpectedly active: $unit"
    fi
  done
}

disable_duplicates() {
  local unit
  for unit in "${DISABLE_SYSTEM_TIMERS[@]}"; do
    systemctl disable --now "$unit" >/dev/null 2>&1 || true
    systemctl stop "${unit%.timer}.service" >/dev/null 2>&1 || true
  done
  for unit in "${DISABLE_USER_TIMERS[@]}"; do
    userctl disable --now "$unit" >/dev/null 2>&1 || true
    userctl stop "${unit%.timer}.service" >/dev/null 2>&1 || true
  done
}

verify_effective() {
  local unit wd exec dropins bad=0
  systemd-analyze verify "${REPLACED_SERVICES[@]}" 'magicscore-bsd-archive-worker@.service'
  for unit in "${REPLACED_SERVICES[@]}"; do
    wd="$(systemctl show "$unit" -p WorkingDirectory --value)"
    exec="$(systemctl show "$unit" -p ExecStart --value)"
    dropins="$(systemctl show "$unit" -p DropInPaths --value)"
    printf 'VERIFY %-50s WD=%s\n' "$unit" "$wd"
    [[ "$wd" == "$ROOT" ]] || { printf '  BAD WorkingDirectory\n' >&2; bad=1; }
    [[ "$exec" == *"$ROOT"* ]] || { printf '  BAD ExecStart=%s\n' "$exec" >&2; bad=1; }
    [[ "$exec" != *'/data/projects/football_predictor_'* && "$exec" != *'/data/staging/'* ]] \
      || { printf '  BAD legacy ExecStart=%s\n' "$exec" >&2; bad=1; }
    [[ "$dropins" == *zzzzzz-main-runtime-cutover.conf* ]] \
      || { printf '  BAD DropInPaths=%s\n' "$dropins" >&2; bad=1; }
  done
  for unit in "${DISABLE_SYSTEM_TIMERS[@]}"; do
    [[ ! -e "/etc/systemd/system/timers.target.wants/$unit" ]] || bad=1
    [[ "$(systemctl is-active "$unit" 2>/dev/null || true)" != active ]] || bad=1
  done
  for unit in "${DISABLE_USER_TIMERS[@]}"; do
    [[ ! -e "/home/$OWNER/.config/systemd/user/timers.target.wants/$unit" ]] || bad=1
    [[ "$(userctl is-active "$unit" 2>/dev/null || true)" != active ]] || bad=1
  done
  (( bad == 0 )) || die "effective systemd verification failed"
}

show_current() {
  local unit fragment dropins
  for unit in "${REPLACED_SERVICES[@]}"; do
    fragment="$(systemctl show "$unit" -p FragmentPath --value 2>/dev/null || true)"
    dropins="$(systemctl show "$unit" -p DropInPaths --value 2>/dev/null || true)"
    printf 'SERVICE=%s\n  FragmentPath=%s\n  DropInPaths=%s\n  WorkingDirectory=%s\n  ExecStart=%s\n' \
      "$unit" "$fragment" "$dropins" \
      "$(systemctl show "$unit" -p WorkingDirectory --value 2>/dev/null || true)" \
      "$(systemctl show "$unit" -p ExecStart --value 2>/dev/null || true)"
  done
}

rollback() {
  local dir=$1 path
  [[ -d "$dir/files" && -f "$dir/unit-state.tsv" ]] || die "invalid backup: $dir"
  stop_target_timers
  if [[ -f "$dir/created-paths.txt" ]]; then
    while IFS= read -r path; do
      [[ "$path" == /etc/systemd/system/*/zzzzzz-main-runtime-cutover.conf ]] \
        || die "unsafe rollback path: $path"
      rm -f "$path"
    done <"$dir/created-paths.txt"
  fi
  cp -a "$dir/files/etc/." /etc/ 2>/dev/null || true
  if [[ -d "$dir/files/home/$OWNER" ]]; then
    cp -a "$dir/files/home/$OWNER/." "/home/$OWNER/"
  fi
  systemctl daemon-reload
  userctl daemon-reload
  restore_timer_state "$dir/unit-state.tsv"
  note "rollback restored $dir"
}

apply_cutover() {
  local applied=0
  assert_timer_window
  make_backup
  assert_timer_window
  trap 'rc=$?; if (( rc != 0 && applied == 1 )); then note "apply failed; rolling back"; rollback "$BACKUP_DIR" || true; fi; exit $rc' EXIT
  applied=1
  stop_target_timers
  assert_oneshots_idle
  install_dropins
  disable_duplicates
  systemctl daemon-reload
  userctl daemon-reload
  verify_effective
  restore_cutover_timers
  verify_cutover_timer_state
  verify_effective
  show_current
  systemctl list-timers --all "${SYSTEM_TIMERS[@]}" --no-pager
  trap - EXIT
  note "APPLIED backup=$BACKUP_DIR"
  note "oneshot services and HTTP collectors were not started"
}

usage() {
  cat <<'EOF'
Usage:
  sudo ./deploy/install_main_runtime_cutover.sh --check
  sudo ./deploy/install_main_runtime_cutover.sh --apply
  sudo ./deploy/install_main_runtime_cutover.sh --rollback /var/backups/magicscore-main-runtime-cutover/<timestamp>
EOF
}

require_root
exec 9>"$LOCK"
flock -n 9 || die "another cutover is active"

case "$MODE" in
  --check)
    repo_guard
    userctl show-environment >/dev/null
    preflight_units
    show_current
    note "CHECK OK (no changes made)"
    ;;
  --apply)
    repo_guard
    userctl show-environment >/dev/null
    preflight_units
    apply_cutover
    ;;
  --rollback)
    [[ -n "$ROLLBACK_DIR" ]] || die "backup path is required"
    rollback "$ROLLBACK_DIR"
    ;;
  -h|--help)
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
