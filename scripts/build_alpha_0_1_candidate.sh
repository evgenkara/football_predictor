#!/usr/bin/env bash
# Alpha 0.1 product gate + slim release candidate. No deployment or provider calls.
set -Eeuo pipefail
umask 077

PROJECT="/data/staging/magicscore-alpha-0.1"
PYTHON="/data/projects/football_predictor/.venv/bin/python"
OUT_DIR="${MAGICSCORE_ALPHA_RELEASE_DIR:-/tmp}"

cd "$PROJECT"
test "$(git branch --show-current)" = "release/alpha-0.1" || {
    echo "ERROR: wrong branch" >&2
    exit 1
}
test -x "$PYTHON"
test -z "$(git status --porcelain --untracked-files=no)" || {
    echo "ERROR: tracked files are modified" >&2
    exit 1
}

SHA="$(git rev-parse HEAD)"
REMOTE_SHA="$(git rev-parse origin/release/alpha-0.1)"
test "$SHA" = "$REMOTE_SHA" || {
    echo "ERROR: local Alpha branch is not at origin/release/alpha-0.1" >&2
    exit 1
}

echo "===== VALIDATE CANDIDATE ARCHIVE (BEFORE TESTS) ====="
mkdir -p "$OUT_DIR"
ARCHIVE="$OUT_DIR/magicscore-alpha-0.1-$SHA.tar.gz"
TEMP="$(mktemp "$ARCHIVE.tmp.XXXXXX")"
trap 'rm -f "$TEMP"' EXIT

# Tracked runtime trees only: no local .env, model artifacts, backups or docs.
git archive --format=tar.gz --output="$TEMP" "$SHA" \
    manage.py requirements.txt \
    api config content_engine data_collector deploy football locale \
    models predictions provider_data scripts web

"$PYTHON" -B - "$TEMP" <<'PY'
import sys
import tarfile
from pathlib import PurePosixPath

required = {
    "manage.py", "requirements.txt", "config/settings.py",
    "config/wsgi.py", "api/urls.py", "web/urls.py",
    "web/templates/web/base.html",
    "web/templates/web/home.html",
    "web/templates/web/match_detail.html",
    "web/static/web/analytics-consent.js",
    "web/static/web/product-analytics.js",
    "web/static/web/probability-profile.js",
    "web/static/web/match-center.css",
    "web/static/web/team-logos/26451.png",
    "web/services/logo_audit.py",
    "web/management/commands/audit_team_logos.py",
    "web/data/team_logo_registry.json",
    "web/data/unavailable_team_logos.json",
    "deploy/magicscore_release_deploy.sh",
    "predictions/services/product_records.py",
}
forbidden = {"artifacts", "cache", "backups", "docs", "datasets", "research"}
with tarfile.open(sys.argv[1], "r:gz") as tar:
    members = tar.getmembers()
    names = {item.name.rstrip("/") for item in members if item.isfile()}
    assert required <= names, f"Missing runtime files: {sorted(required - names)}"
    for item in members:
        path = PurePosixPath(item.name)
        assert not path.is_absolute() and ".." not in path.parts, item.name
        # Match the VPS policy: forbid root data directories only.
        # football/research is legitimate tracked Python source.
        assert path.parts[0] not in forbidden, item.name
        assert item.isfile() or item.isdir(), f"Unexpected archive member: {item.name}"
assert members, "Empty archive"
print(f"Archive contract PASS: {len(names)} tracked files")
PY

SIZE="$(stat -c %s "$TEMP")"
test "$SIZE" -le $((50 * 1024 * 1024)) || {
    echo "ERROR: release archive exceeds 50 MiB" >&2
    exit 1
}
echo "===== ALPHA 0.1 PRODUCT RELEASE GATE ====="
echo "Commit: $SHA"
echo "Isolated PostgreSQL test database / no production modifications"

"$PYTHON" -B <<'PY'
import os
from pathlib import Path
from uuid import uuid4
from dotenv import load_dotenv

assert Path.cwd().resolve() == Path("/data/staging/magicscore-alpha-0.1")
load_dotenv("/data/projects/football_predictor/.env", override=False)
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

import django
django.setup()

from django.conf import settings
from django.core.management import call_command

db = settings.DATABASES["default"]
host = str(db.get("HOST") or "").strip()
assert db["ENGINE"] == "django.db.backends.postgresql"
assert host in {"", "localhost", "127.0.0.1", "::1"} or host.startswith("/")
db.setdefault("TEST", {})["NAME"] = "test_magicscore_alpha_" + uuid4().hex[:12]

call_command("check")
call_command("makemigrations", check=True, dry_run=True, verbosity=1)
call_command(
    "test",
    "web",
    "api",
    "predictions.test_product_sync",
    "predictions.test_match_analysis",
    "predictions.test_match_analysis_narrative",
    "data_collector.tests.test_api_football_recent",
    "tests.safe.test_stage2d_release_safety",
    interactive=False,
    keepdb=False,
    verbosity=1,
)
PY

if command -v node >/dev/null 2>&1; then
    node --check web/static/web/probability-profile.js
fi

mv -f "$TEMP" "$ARCHIVE"
trap - EXIT
sha256sum "$ARCHIVE"
ls -lh "$ARCHIVE"
echo "CANDIDATE CREATED. NOT DEPLOYED."
echo "Production deployment requires separate review and approval."
