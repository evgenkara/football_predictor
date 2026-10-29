#!/usr/bin/env bash
# Install bounded LOCAL career-focus timer on the existing API-Football worker.
# No new API HTTP, no VPS access, no checkout switching, no .env editing.
set -euo pipefail

if (( EUID != 0 )); then
  echo "Run with sudo from the installed worker checkout" >&2
  exit 2
fi

OWNER_UNIT="magicscore-full-archive@api_football.service"
ROOT="$(systemctl show "$OWNER_UNIT" -p WorkingDirectory --value 2>/dev/null || true)"
USER_NAME="$(systemctl show "$OWNER_UNIT" -p User --value 2>/dev/null || true)"
if [[ -z "$ROOT" || ! -d "$ROOT" || -z "$USER_NAME" ]]; then
  echo "Cannot safely identify the active API-Football archive owner: $OWNER_UNIT" >&2
  exit 3
fi
CMD="$ROOT/provider_data/management/commands/focus_upcoming_player_careers.py"
if [[ ! -x "$ROOT/.venv/bin/python" || ! -f "$ROOT/manage.py" || ! -f "$CMD" ]]; then
  echo "Active archive workdir is missing Python or focused command: $ROOT" >&2
  exit 3
fi
if ! grep -q 'max-new-player-tasks' "$CMD" || ! grep -q 'past-hours' "$CMD"; then
  echo "Focus repair is not deployed in the ACTIVE worker checkout: $ROOT" >&2
  exit 3
fi
# One owner; don't silently install a second timer from a different checkout.
SERVICE="/etc/systemd/system/magicscore-player-career-focus.service"
TIMER="/etc/systemd/system/magicscore-player-career-focus.timer"
if [[ -e "$SERVICE" || -e "$TIMER" ]]; then
  echo "Timer already has units; review existing config before modifying" >&2
  exit 4
fi
cat > "$SERVICE" <<EOF
[Unit]
Description=Magicscore API-Football 48h matchday player career queue focus
After=postgresql.service
Wants=postgresql.service

[Service]
Type=oneshot
User=$USER_NAME
WorkingDirectory=$ROOT
EnvironmentFile=-$ROOT/.env
ExecStart=$ROOT/.venv/bin/python -B manage.py focus_upcoming_player_careers --apply --hours 48 --past-hours 48 --max-players 5000 --max-new-player-tasks 300 --max-new-squads 50
TimeoutStartSec=600
MemoryMax=1200M
CPUQuota=50%
Nice=10
IOSchedulingClass=idle
NoNewPrivileges=true
PrivateTmp=true
UMask=0077
StandardOutput=journal
StandardError=journal
EOF
cat > "$TIMER" <<'EOF'
[Unit]
Description=Magicscore matchday player career focus every 15 minutes

[Timer]
OnBootSec=5min
OnUnitInactiveSec=15min
AccuracySec=30s
Unit=magicscore-player-career-focus.service

[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload
systemctl enable --now magicscore-player-career-focus.timer
echo "FOCUS_TIMER_INSTALLED ROOT=$ROOT USER=$USER_NAME"
systemctl list-timers --no-pager magicscore-player-career-focus.timer
