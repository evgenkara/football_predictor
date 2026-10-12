#!/usr/bin/env bash
set -euo pipefail
PROJECT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT"
mkdir -p logs research/output/readiness
exec >> logs/value_research_readiness.log 2>&1
exec 9>logs/value_research_readiness.lock
flock -n 9 || exit 0
exec "$PROJECT/.venv/bin/python" manage.py audit_value_research_readiness "$@"
