#!/usr/bin/env bash

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DUMP="backups/football_predictor.dump"

echo "======================================"
echo "GITHUB -> FOOTBALL PREDICTOR"
echo "======================================"

echo "[1/5] Pulling repository..."

git pull
git lfs pull

if [ ! -f "$DUMP" ]; then
    echo "ERROR: $DUMP not found"
    exit 1
fi

echo "[2/5] Checking dump..."

pg_restore -l "$DUMP" >/dev/null

echo ""
echo "WARNING: local football_predictor database will be replaced."
read -r -p "Continue? [y/N] " answer

if [[ "$answer" != "y" && "$answer" != "Y" ]]; then
    echo "Cancelled."
    exit 0
fi

echo "[3/5] Recreating database..."

sudo -u postgres dropdb \
    --if-exists \
    football_predictor

sudo -u postgres createdb \
    -O football \
    football_predictor

echo "[4/5] Restoring database..."

pg_restore \
    -h 127.0.0.1 \
    -U football \
    -d football_predictor \
    "$DUMP"

echo "[5/5] Checking Django..."

if [ -x ".venv/bin/python" ]; then

    .venv/bin/python manage.py check

    echo ""
    .venv/bin/python manage.py audit_laliga

else
    echo "WARNING: .venv not found."
fi

echo ""
echo "======================================"
echo "SYNC RESTORE FINISHED"
echo "======================================"
