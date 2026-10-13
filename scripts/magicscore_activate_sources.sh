#!/usr/bin/env bash
# One local activation: verified repo, offline normalization, optional odds timer.
# Does not alter VPS, switch model versions, or import any product payload.
set -Eeuo pipefail

PROJECT=/data/projects/football_predictor
PY="$PROJECT/.venv/bin/python"
MODE="${1:-offline}"
[[ "$MODE" == offline || "$MODE" == --enable-free-odds || "$MODE" == --enable-collectors ]] || {
    echo "Usage: bash scripts/magicscore_activate_sources.sh [offline|--enable-free-odds|--enable-collectors]" >&2
    exit 2
}
cd "$PROJECT"

[[ -f .env && -x "$PY" ]] || {
    echo "STOP: project .env or venv missing" >&2; exit 1;
}
[[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/main)" ]] || {
    echo "STOP: update to tested origin/main first; refusing divergent checkout" >&2
    exit 1
}
"$PY" -B manage.py check
"$PY" -B manage.py migrate --check --noinput
if [[ "$MODE" == offline ]]; then
    # Single focused rollout regression gate. Django creates a disposable test DB.
    "$PY" -B manage.py test provider_data.test_full_football_sources --noinput
fi

if [[ "$MODE" == --enable-free-odds || "$MODE" == --enable-collectors ]]; then
    # Read .env safely without printing credentials or any other values.
    if ! ACTIVATION_MODE="$MODE" "$PY" - <<'PY'
import os
from dotenv import dotenv_values
cfg = dotenv_values(".env")
keys = ["MAGICSCORE_FREE_ODDS_COLLECT_ENABLED"]
if os.environ.get("ACTIVATION_MODE") == "--enable-collectors":
    keys.append("MAGICSCORE_NONODDS_COLLECT_ENABLED")
raise SystemExit(0 if all(cfg.get(k) == "1" for k in keys) else 1)
PY
    then
        echo "STOP: .env must explicitly enable the selected collector timers" >&2
        exit 1
    fi
    sudo install -m 0644 deploy/systemd/magicscore-free-odds.service \
        /etc/systemd/system/magicscore-free-odds.service
    sudo install -m 0644 deploy/systemd/magicscore-free-odds.timer \
        /etc/systemd/system/magicscore-free-odds.timer
    if [[ "$MODE" == --enable-collectors ]]; then
        sudo install -m 0644 deploy/systemd/magicscore-nonodds-sources.service \
            /etc/systemd/system/magicscore-nonodds-sources.service
        sudo install -m 0644 deploy/systemd/magicscore-nonodds-sources.timer \
            /etc/systemd/system/magicscore-nonodds-sources.timer
    fi
    sudo systemctl daemon-reload
    sudo systemctl enable --now magicscore-free-odds.timer
    if [[ "$MODE" == --enable-collectors ]]; then
        sudo systemctl enable --now magicscore-nonodds-sources.timer
    fi
    sudo systemctl --no-pager status magicscore-free-odds.timer
    if [[ "$MODE" == --enable-collectors ]]; then
        sudo systemctl --no-pager status magicscore-nonodds-sources.timer
    fi
    echo "COLLECTORS: enabled with explicit .env consent and provider quotas"
    exit 0
fi

# Replace unsafe implicit-HTTP unit with pure offline schedule.
mkdir -p logs
sudo install -m 0644 deploy/systemd/magicscore-provider-details-normalize.service \
    /etc/systemd/system/magicscore-provider-details-normalize.service
sudo install -m 0644 deploy/systemd/magicscore-provider-details-normalize.timer \
    /etc/systemd/system/magicscore-provider-details-normalize.timer
sudo systemctl daemon-reload
sudo systemctl start magicscore-provider-details-normalize.service
sudo systemctl enable --now magicscore-provider-details-normalize.timer
sudo systemctl --no-pager status magicscore-provider-details-normalize.timer
echo "LOCAL OFFLINE NINE-SOURCE NORMALIZATION: ENABLED; HTTP=0"
echo "VPS: unchanged; product sync must wait for web runtime schema v5"
