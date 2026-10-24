#!/usr/bin/env bash
# Install the local workstation timer only after PR acceptance + merge.
# sudo MAGICSCORE_PFL_EXPECTED_SHA=<merged SHA> bash ... --enable
set -Eeuo pipefail
umask 077

[[ "$(id -u)" -eq 0 ]] || { echo "Run this installer with sudo" >&2; exit 1; }
USER_NAME="${SUDO_USER:-}"
[[ -n "$USER_NAME" && "$USER_NAME" != root ]] \
  || { echo "Expected an explicit non-root sudo user" >&2; exit 1; }
MODE="${1:---preview}"
[[ "$MODE" == --preview || "$MODE" == --enable ]] \
  || { echo "Usage: sudo ... [--preview|--enable]" >&2; exit 1; }
PROJECT="${MAGICSCORE_PFL_WORKTREE:-/data/projects/football_predictor_pfl_coverage_168}"
PY="${MAGICSCORE_PFL_PYTHON:-/data/projects/football_predictor/.venv/bin/python}"
EXPECTED="${MAGICSCORE_PFL_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[a-f0-9]{40}$ ]] || { echo "Expected exact 40-char GitHub merge SHA" >&2; exit 1; }
[[ -f "$PROJECT/manage.py" && -x "$PY" ]] || { echo "Collector worktree/venv missing" >&2; exit 1; }
[[ "$(git -C "$PROJECT" rev-parse HEAD)" == "$EXPECTED" ]] \
  || { echo "Refusing unpinned collector source" >&2; exit 1; }
[[ -z "$(git -C "$PROJECT" status --porcelain --untracked-files=no)" ]] \
  || { echo "Dirty collector worktree" >&2; exit 1; }
[[ -r "$PROJECT/.env" ]] || { echo "Collector .env missing" >&2; exit 1; }
OUTBOX="/data/projects/.magicscore-pfl-outbox"
KEY="/home/$USER_NAME/.ssh/magicscore_product_sync"
[[ -f "$KEY" ]] || { echo "Restricted magicsync key missing" >&2; exit 1; }

if [[ "$MODE" == --preview ]]; then
  echo "PFL TIMER INSTALL PREVIEW"
  echo "SHA=$EXPECTED USER=$USER_NAME PROJECT=$PROJECT"
  echo "SCHEDULE=hourly; LIMIT=2 matches/run, max 16 PFL HTTP/24h"
  echo "LOCAL_DATA_DELIVERY=restricted magicsync only, no code deploy"
  exit 0
fi

install -d -m 0755 /etc/magicscore
install -d -o "$USER_NAME" -g "$USER_NAME" -m 0700 "$OUTBOX"
cat >/etc/magicscore/pfl-coverage.env <<EOF
MAGICSCORE_PFL_WORKTREE=$PROJECT
MAGICSCORE_PFL_PYTHON=$PY
MAGICSCORE_PFL_OUTBOX=$OUTBOX
MAGICSCORE_PFL_SEND=1
MAGICSCORE_PFL_SYNC_TARGET=magicsync@173.212.235.213
MAGICSCORE_PFL_SYNC_KEY=$KEY
MAGICSCORE_PFL_REMOTE_INBOX=/var/lib/magicscore-sync/inbox/product.json.gz
MAGICSCORE_DEV_ENV=/data/projects/football_predictor/.env
EOF
chmod 0640 /etc/magicscore/pfl-coverage.env

cat >/etc/systemd/system/magicscore-pfl-coverage.service <<EOF
[Unit]
Description=Magicscore verified PFL First+Second League postmatch coverage
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$PROJECT
EnvironmentFile=/etc/magicscore/pfl-coverage.env
ExecStart=/usr/bin/bash $PROJECT/scripts/pfl_postmatch_coverage_cycle.sh
NoNewPrivileges=true
PrivateTmp=false
MemoryMax=1G
TasksMax=100
TimeoutStartSec=240
EOF

cat >/etc/systemd/system/magicscore-pfl-coverage.timer <<'EOF'
[Unit]
Description=Hourly bounded Ukrainian PFL postmatch coverage

[Timer]
OnCalendar=hourly
RandomizedDelaySec=120
Persistent=true
Unit=magicscore-pfl-coverage.service

[Install]
WantedBy=timers.target
EOF
chmod 0644 /etc/systemd/system/magicscore-pfl-coverage.service \
  /etc/systemd/system/magicscore-pfl-coverage.timer
systemctl daemon-reload
systemctl enable --now magicscore-pfl-coverage.timer
systemctl list-timers magicscore-pfl-coverage.timer --no-pager
echo "PFL COVERAGE TIMER INSTALLED: USER=$USER_NAME SHA=$EXPECTED"
