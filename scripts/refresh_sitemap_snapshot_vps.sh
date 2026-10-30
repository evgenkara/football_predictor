#!/usr/bin/env bash
# Offline VPS-only sitemap snapshot refresh. Never calls external providers.
set -Eeuo pipefail

APP=/opt/magicscore/app
PYTHON=""
for candidate in \
    /opt/magicscore/venv/bin/python \
    /opt/magicscore/.venv/bin/python \
    /opt/magicscore/app/.venv/bin/python
do
    if [ -x "$candidate" ]; then
        PYTHON="$candidate"
        break
    fi
done

if [ -z "$PYTHON" ]; then
    echo "SITEMAP_SNAPSHOT=FAILED REASON=venv_python_not_found" >&2
    exit 1
fi

cd "$APP"
exec "$PYTHON" manage.py refresh_sitemap_players
