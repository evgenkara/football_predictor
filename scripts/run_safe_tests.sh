#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/python" ]]; then
    PYTHON="$VIRTUAL_ENV/bin/python"
elif [[ -x "$REPO_ROOT/.venv/bin/python" ]]; then
    PYTHON="$REPO_ROOT/.venv/bin/python"
elif [[ -x "$REPO_ROOT/venv/bin/python" ]]; then
    PYTHON="$REPO_ROOT/venv/bin/python"
else
    PYTHON="python3"
fi

echo "Running isolated safe tests only: tests.safe tests.api tests.web"
echo "Django settings: config.settings_test"
echo "Database: in-memory SQLite; PostgreSQL and collectors are not used"

exec "$PYTHON" manage.py test tests.safe tests.api tests.web \
    --settings=config.settings_test \
    --verbosity=2
