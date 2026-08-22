#!/usr/bin/env bash

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

DUMP="backups/football_predictor.dump"

echo "======================================"
echo "FOOTBALL PREDICTOR -> GITHUB"
echo "======================================"

mkdir -p backups

echo "[1/4] Creating PostgreSQL dump..."

pg_dump \
    -h 127.0.0.1 \
    -U football \
    -Fc \
    football_predictor \
    -f "$DUMP"

echo "[2/4] Checking dump..."

pg_restore -l "$DUMP" >/dev/null

echo "[OK] Database dump created."

echo "[3/4] Staging project..."

git add -A

if git diff --cached --quiet; then
    echo "Nothing changed. Nothing to push."
    exit 0
fi

MESSAGE="${1:-Sync football predictor $(date '+%Y-%m-%d %H:%M')}"

git commit -m "$MESSAGE"

echo "[4/4] Pushing..."

git push

echo ""
echo "======================================"
echo "SYNC PUSH FINISHED"
echo "======================================"
