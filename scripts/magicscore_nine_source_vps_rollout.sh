#!/usr/bin/env bash
# Production web runtime + schema-v5 Product Sync from canonical main.
# Explicit invocation only. Relies on the existing VPS deployer for DB
# backup, migration checks, atomic symlink cutover and failure rollback.
set -Eeuo pipefail
umask 077

PROJECT=/data/projects/football_predictor
VPS=173.212.235.213
REMOTE="root@$VPS"
SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=yes)
SCP=(scp -o BatchMode=yes -o StrictHostKeyChecking=yes)

cd "$PROJECT"
[[ -f .env && -x .venv/bin/python ]] || {
    echo "STOP: project .env or Python venv missing" >&2
    exit 1
}
[[ "$(git branch --show-current)" == "main" ]] || {
    echo "STOP: VPS releases must originate from main" >&2
    exit 1
}
[[ "$(git rev-parse HEAD)" == "$(git rev-parse origin/main)" ]] || {
    echo "STOP: local main differs from origin/main" >&2
    exit 1
}
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || {
    echo "STOP: dirty tracked checkout" >&2
    exit 1
}
SHA="$(git rev-parse HEAD)"

# Validate the target before constructing or transmitting an archive.
"${SSH[@]}" "$REMOTE" 'test -x /opt/magicscore/bin/deploy_magicscore.sh && test -L /opt/magicscore/app' || {
    echo "STOP: VPS release deployer or active symlink unavailable" >&2
    exit 1
}

echo "=== BUILD CANONICAL WEB-ONLY RELEASE ==="
bash scripts/build_web_only_candidate.sh
ARCHIVE="/tmp/magicscore-web-$SHA.tar.gz"
[[ -s "$ARCHIVE" ]] || { echo "STOP: release archive missing" >&2; exit 1; }

echo "=== DEPLOY WEB RUNTIME TO VPS (BACKUP + ROLLBACK GUARDS) ==="
"${SCP[@]}" "$ARCHIVE" "$REMOTE:/tmp/magicscore-$SHA.tar.gz"
"${SSH[@]}" "$REMOTE" "/opt/magicscore/bin/deploy_magicscore.sh '$SHA' '/tmp/magicscore-$SHA.tar.gz'"

echo "=== VERIFY VPS PRODUCT IMPORTER SUPPORTS PREMATCH SCHEMA V7 ==="
"${SSH[@]}" "$REMOTE" 'grep -Eq "^PREMATCH_PRODUCT_SCHEMA_VERSION[[:space:]]*=[[:space:]]*7([[:space:]]|$)" /opt/magicscore/app/predictions/services/product_sync.py && systemctl is-active --quiet magicscore-web.service' || {
    echo "STOP: VPS importer/schema or web status mismatch; Product Sync not pushed" >&2
    exit 1
}

echo "=== PUSH PRODUCT USING EXISTING GUARDED SSH+SYSTEMD PIPELINE ==="
bash scripts/magicscore_product_sync_push.sh

echo "=== VERIFY VPS IMPORT RESULT ==="
"${SSH[@]}" "$REMOTE" 'test "$(systemctl show magicscore-product-import.service -p Result --value)" = success' || {
    echo "STOP: remote product import did not report success" >&2
    exit 1
}
echo "NINE-SOURCE PRODUCT SYNC: COMPLETE; explicit sender schema contract verified; VPS web active"
