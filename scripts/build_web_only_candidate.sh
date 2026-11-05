#!/usr/bin/env bash
# Canonical-main site runtime archive; allows only bounded manual PFL refresh, no background collectors.
set -Eeuo pipefail
umask 077

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${MAGICSCORE_WEB_PYTHON:-/data/projects/football_predictor/.venv/bin/python}"
ENV_FILE="${MAGICSCORE_DEV_ENV:-/data/projects/football_predictor/.env}"
OUTPUT_DIR="$(printenv MAGICSCORE_WEB_RC_DIR || true)"
if [[ -z "$OUTPUT_DIR" ]]; then OUTPUT_DIR="/tmp"; fi
EXPECTED_REF="${MAGICSCORE_WEB_EXPECTED_REF:-origin/main}"
cd "$ROOT"
export MAGICSCORE_DEV_ENV="$ENV_FILE"

[[ "$(git rev-parse HEAD)" == "$(git rev-parse "$EXPECTED_REF")" ]] || {
    echo "STOP: local checkout differs from fetched release branch" >&2
    exit 1
}
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || {
    echo "STOP: tracked worktree changes must not enter the release" >&2
    exit 1
}
[[ -x "$PY" ]] || { echo "Missing local Python venv" >&2; exit 1; }

SHA="$(git rev-parse HEAD)"
WORK="$(mktemp -d /tmp/magicscore-web-rc.XXXXXXXX)"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

echo "===== 1. ARCHIVE TRACKED WEB RUNTIME ====="
git archive --format=tar --output="$WORK/git-source.tar" "$SHA" \
    manage.py requirements.txt \
    config api web football predictions provider_data data_collector chronicle locale deploy scripts/refresh_sitemap_snapshot_vps.sh

"$PY" -B - "$WORK/git-source.tar" "$WORK/candidate.tar.gz" "$SHA" <<'PY'
import gzip
import hashlib
import io
import json
import sys
import tarfile
from pathlib import PurePosixPath

source_path, target_path, sha = sys.argv[1:]
roots = {
    "manage.py", "requirements.txt", "config", "api", "web",
    "football", "predictions", "provider_data", "data_collector",
    "chronicle", "locale", "deploy", "scripts",
}
forbidden_roots = {"artifacts", "cache", "backups", "docs", "datasets", "research", "scripts"}
allowed_commands = {
    "predictions/management/commands/import_magicscore_product.py",
    "web/management/commands/audit_team_logos.py",
    "web/management/commands/audit_product_integrity.py",
    "web/management/commands/refresh_pfl_second_standings.py",
    "web/management/commands/refresh_pfl_first_standings.py",
    "web/management/commands/refresh_pfl_postmatch_standings.py",
    "web/management/commands/enrich_player_wikimedia.py",
    "web/management/commands/refresh_sitemap_players.py",
    "web/management/commands/audit_player_sitemap_quality.py",
    "web/services/wikimedia_enrichment.py",
    "web/migrations/0002_wikimedia_player_enrichment.py",
}
required = {
    "manage.py", "requirements.txt", "config/settings.py", "config/wsgi.py",
    "web/urls.py", "web/legal_views.py", "web/templates/web/base.html",
    "web/templates/web/home.html", "web/templates/web/match_detail.html",
    "web/static/web/analytics-consent.js",
    "web/static/web/product-analytics.js",
    "web/static/web/match-center.js",
    "web/static/web/match-center.css",
    "web/static/web/probability-profile.js",
    "api/v1/probability_profile.py",
    "predictions/services/prediction_engine_vnext/__init__.py",
    "predictions/services/prediction_engine_vnext/serving.py",
    "predictions/services/public_market_consensus.py",
    "predictions/services/prediction_engine_vnext/snapshot_bridge.py",
    "predictions/services/prediction_engine_vnext/unified.py",
    "predictions/services/prediction_engine_vnext/market.py",
    "predictions/services/prediction_engine_vnext/api_football_adapter.py",
    "web/static/web/team-logos/26451.png",
    "web/static/web/team-logos/ATTRIBUTION.md",
    "web/static_version.py", "web/services/media.py",
    "web/services/logo_registry.py", "web/services/logo_audit.py",
    "web/management/__init__.py",
    "web/management/commands/__init__.py",
    "web/management/commands/audit_team_logos.py",
    "web/management/commands/refresh_pfl_second_standings.py",
    "web/management/commands/refresh_pfl_first_standings.py",
    "web/management/commands/refresh_pfl_postmatch_standings.py",
    "web/data/team_logo_registry.json",
    "web/data/unavailable_team_logos.json",
    "api/urls.py",
    "predictions/services/product_records.py",
    "predictions/services/pro_analytics_access.py",
    # Import dependency of web.services.pro_set_piece_preview.
    "predictions/services/pro_set_piece_counts.py",
    "predictions/services/pro_set_piece_history.py",
    "web/services/pro_set_piece_preview.py",
    "predictions/management/commands/import_magicscore_product.py",
    "provider_data/__init__.py",
    "provider_data/apps.py",
    "provider_data/admin.py",
    "provider_data/models.py",
    "provider_data/migrations/__init__.py",
    "provider_data/migrations/0001_initial.py",
    "provider_data/migrations/0002_providersnapshotcapability.py",
    "provider_data/migrations/0003_providerplayermatchobservation.py",
    "web/management/commands/refresh_sitemap_players.py",
    "web/control_views.py",
    "web/services/control_telemetry.py",
    "web/templates/web/control_center.html",
    "web/static/web/control-center.css",
    "web/migrations/0004_controltelemetrysnapshot.py",
    "web/migrations/0005_controltelemetry_schema_v2.py",
    "web/migrations/0006_controltelemetry_schema_v3.py",
    "web/services/sitemap_players_snapshot.py",
    "scripts/refresh_sitemap_snapshot_vps.sh",
    "deploy/systemd/magicscore-sitemap-snapshot.service",
    "deploy/systemd/magicscore-sitemap-snapshot.timer",
    "provider_data/migrations/0004_providerplayermatchobservation_is_complete.py",
    "provider_data/migrations/0005_providerentityidentifier.py",
    "provider_data/migrations/0006_providermatchlineupobservation_and_more.py",
}
def permitted(name):
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts:
        raise ValueError("Unsafe path: " + name)
    if name == "scripts/refresh_sitemap_snapshot_vps.sh":
        return True
    if not p.parts or p.parts[0] in forbidden_roots:
        return False
    if p.parts[0] not in roots:
        return False
    if set(p.parts) & {"tests", "__pycache__", ".pytest_cache", "research"}:
        return False
    filename = p.name
    if filename == ".env" or filename.startswith(".env.") or p.suffix.lower() in {".pem", ".key"}:
        return False
    if filename.startswith("test_") or filename in {"tests.py", "conftest.py"}:
        return False
    if p.parts[0] == "deploy":
        return name in {
            "deploy/magicscore_release_deploy.sh",
            "deploy/systemd/magicscore-sitemap-snapshot.service",
            "deploy/systemd/magicscore-sitemap-snapshot.timer",
        }
    # Keep database state models and migrations. Remove provider collection
    # clients, schedulers, identity labs and all their entrypoints.
    if p.parts[0] == "data_collector":
        return (
            name in {
                "data_collector/__init__.py", "data_collector/apps.py",
                "data_collector/admin.py", "data_collector/models.py",
            }
            or (len(p.parts) >= 2 and p.parts[1] == "migrations")
        )
    # Only model/schema + read-only product services. No local model arena,
    # model-fitting, Telegram publishing, or prediction jobs on the VPS.
    if p.parts[0] == "predictions":
        if name in {
            "predictions/__init__.py", "predictions/apps.py",
            "predictions/admin.py", "predictions/models.py",
            "predictions/services/__init__.py",
            "predictions/services/product_records.py",
            "predictions/services/product_sync.py",
            "predictions/services/public_market_consensus.py",
            "predictions/services/product_entitlements.py",
            "predictions/services/pro_analytics_access.py",
            "predictions/services/match_analysis.py",
            "predictions/services/match_analysis_narrative.py",
            # Pure coherent GOAL candidate, no HTTP/fitting/DB access.
            "predictions/services/pro_analytics_goals.py",
            # Read-only PRO corners/cards prediction from saved historical
            # statistics. Local prospective recorder stays on workstation.
            "predictions/services/pro_set_piece_counts.py",
            "predictions/services/pro_set_piece_history.py",
            "predictions/management/__init__.py",
            "predictions/management/commands/__init__.py",
        } or name in allowed_commands:
            return True
        # Strict read-only modules for the probability comparison API.
        if (
            len(p.parts) == 4
            and p.parts[1:3] == ("services", "prediction_engine_vnext")
        ):
            return p.name in {
                "__init__.py", "serving.py", "snapshot_bridge.py",
                "unified.py", "market.py", "api_football_adapter.py",
            }
        return len(p.parts) >= 2 and p.parts[1] == "migrations"
    if p.parts[0] == "provider_data":
        # Installed Django app; preserve its exact migration history, but
        # do NOT ship adapters, provider clients, raw stores, or collectors.
        return (
            name in {
                "provider_data/__init__.py",
                "provider_data/apps.py",
                "provider_data/admin.py",
                "provider_data/models.py",
                # Pure model definitions required by Django ORM/migrations.
                # Archive HTTP clients and orchestration remain EXCLUDED.
                "provider_data/archive_models.py",
                "provider_data/product_models.py",
                "provider_data/product_delivery.py",
            }
            or (len(p.parts) >= 2 and p.parts[1] == "migrations")
        )
    if p.parts[0] == "chronicle":
        return (
            name in {
                "chronicle/__init__.py", "chronicle/apps.py",
                "chronicle/admin.py", "chronicle/models.py",
            }
            or (len(p.parts) >= 2 and p.parts[1] == "migrations")
        )
    if "management" in p.parts and "commands" in p.parts:
        return filename == "__init__.py" or name in allowed_commands
    return True

retained = []
from contextlib import ExitStack
with ExitStack() as stack:
    src = stack.enter_context(tarfile.open(source_path, "r"))
    out = stack.enter_context(open(target_path, "wb"))
    gz = stack.enter_context(gzip.GzipFile(
        fileobj=out, mode="wb", filename="", mtime=0, compresslevel=9
    ))
    dst = stack.enter_context(tarfile.open(fileobj=gz, mode="w|"))
    for member in src:
        if not member.isfile() or not permitted(member.name):
            continue
        stream = src.extractfile(member)
        if stream is None:
            raise RuntimeError(member.name)
        data = stream.read()
        entry = tarfile.TarInfo(member.name)
        entry.size = len(data)
        entry.mtime = 0
        entry.uid = entry.gid = 0
        entry.uname = entry.gname = ""
        entry.mode = 0o644
        dst.addfile(entry, io.BytesIO(data))
        retained.append(member.name)

    metadata = {
        "release_type": "magicscore_web_only",
        "git_sha": sha,
        "base": "canonical_main_web_runtime_with_live_clock_and_market_profile",
        "no_background_collector_or_model_execution": True,
        "bounded_manual_pfl_standings_refresh": True,
        "production_deployed": False,
    }
    data = (json.dumps(metadata, sort_keys=True, indent=2) + "\n").encode()
    manifest = tarfile.TarInfo("WEB_RELEASE_MANIFEST.json")
    manifest.size = len(data)
    manifest.mode = 0o644
    manifest.mtime = 0
    dst.addfile(manifest, io.BytesIO(data))

missing = required - set(retained)
if missing:
    raise RuntimeError("Missing essential web runtime files: " + repr(sorted(missing)))
if not retained:
    raise RuntimeError("Empty web release")
print("Web runtime files:", len(retained))
print("Runtime commit:", sha)
print("Candidate SHA256:", hashlib.sha256(open(target_path, "rb").read()).hexdigest())
PY

[[ "$(stat -c '%s' "$WORK/candidate.tar.gz")" -le $((50*1024*1024)) ]] || {
    echo "STOP: deployment archive exceeds 50 MiB" >&2
    exit 1
}

echo "===== 2. CHECK UNPACKED WEB RUNTIME (NO DB CHANGES) ====="
mkdir -p "$WORK/unpacked"
tar -xzf "$WORK/candidate.tar.gz" -C "$WORK/unpacked"
(
    cd "$WORK/unpacked"
    export PYTHONDONTWRITEBYTECODE=1
    "$PY" -B - <<'PY'
import os
from dotenv import load_dotenv

load_dotenv(os.environ["MAGICSCORE_DEV_ENV"], override=False)
os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
import django
django.setup()

from django.core.management import call_command
call_command("check")
call_command("makemigrations", check=True, dry_run=True, verbosity=1)
call_command("collectstatic", dry_run=True, interactive=False, verbosity=0)
from predictions.services.pro_set_piece_counts import predict_from_history
from predictions.services.pro_set_piece_history import load_set_piece_rows
from web.services.pro_set_piece_preview import set_piece_preview
assert callable(predict_from_history) and callable(load_set_piece_rows)
assert callable(set_piece_preview)
print("UNPACKED PRO SET-PIECE READ-ONLY IMPORTS: PASS")
print("UNPACKED WEB RUNTIME: PASS")
PY
)

echo "===== 3. FULL LOCAL WEB PRODUCT TEST GATE ====="
"$PY" -B - <<'PY'
import os
from uuid import uuid4
from dotenv import load_dotenv

load_dotenv(os.environ["MAGICSCORE_DEV_ENV"], override=False)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
import django
django.setup()

from django.conf import settings
from django.core.management import call_command

db = settings.DATABASES["default"]
host = str(db.get("HOST") or "").strip()
assert db["ENGINE"] == "django.db.backends.postgresql", "Only local PostgreSQL test DB is allowed"
assert host in ("", "localhost", "127.0.0.1", "::1") or host.startswith("/"), "Remote DB prohibited"
db.setdefault("TEST", {})["NAME"] = "test_magicscore_web_main_" + uuid4().hex[:12]

call_command("check")
call_command("makemigrations", check=True, dry_run=True)
call_command(
    "test",
    "web", "api",
    "provider_data.test_pfl_official_logos",
    "provider_data.test_product_delivery",
    "predictions.test_product_sync",
    "predictions.test_public_market_consensus",
    "predictions.test_live_clock_transport",
    "predictions.test_match_analysis",
    "predictions.test_match_analysis_narrative",
    interactive=False,
    keepdb=False,
    verbosity=1,
)
print("CANONICAL MAIN WEB INTEGRATION TESTS: PASS")
PY
if command -v node >/dev/null; then
    node --check web/static/web/match-center.js
    node --check web/static/web/probability-profile.js
fi

echo "===== 4. PUBLISH CANDIDATE LOCALLY ====="
mkdir -p "$OUTPUT_DIR"
ARCHIVE="$OUTPUT_DIR/magicscore-web-$SHA.tar.gz"
if [[ -e "$ARCHIVE" ]]; then
    cmp -s "$ARCHIVE" "$WORK/candidate.tar.gz" || {
        echo "STOP: a different candidate already exists at $ARCHIVE" >&2
        exit 1
    }
else
    install -m 600 "$WORK/candidate.tar.gz" "$ARCHIVE"
fi
sha256sum "$ARCHIVE"
ls -lh "$ARCHIVE"
echo "WEB RELEASE CANDIDATE READY; VPS NOT MODIFIED."
echo "Do not run deployer until current VPS commit and migration compatibility are verified."
