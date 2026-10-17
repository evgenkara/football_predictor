#!/usr/bin/env bash

set -Eeuo pipefail
umask 027


# ============================================================
# CONFIG
# ============================================================

BASE="/opt/magicscore"

APP="${BASE}/app"
RELEASES="${BASE}/releases"
BACKUPS="${BASE}/backups"
BIN="${BASE}/bin"

ENV_FILE="${BASE}/.env"
VENV="${BASE}/.venv"

SERVICE="magicscore-web.service"

APP_USER="magicscore"
APP_GROUP="magicscore"

PYTHON="${VENV}/bin/python"

ENV_EXEC="${BIN}/env_exec.py"

KEEP_RELEASES=3
KEEP_DB_BACKUPS=10
MAX_ARCHIVE_MB=50


# ============================================================
# INPUT
# ============================================================

HASH="${1:-}"

if ! [[ "${HASH}" =~ ^[0-9a-f]{7,40}$ ]]; then
    echo "ERROR: usage:"
    echo "  $0 <git-hash> [archive]"
    exit 2
fi

ARCHIVE="${2:-/tmp/magicscore-${HASH}.tar.gz}"

STAMP="$(
    date +%Y%m%d_%H%M%S
)"

STAGE="${RELEASES}/.staging-${HASH}-$$"
FINAL="${RELEASES}/${HASH}"

DB_BACKUP="${BACKUPS}/db_${STAMP}.dump"

LIST_FILE="/tmp/magicscore-${HASH}-contents-$$.txt"

PREVIOUS_TARGET=""
CUTOVER_DONE=0


# ============================================================
# HELPERS
# ============================================================

section() {
    echo
    echo "============================================================"
    echo "$1"
    echo "============================================================"
}


die() {
    echo
    echo "ERROR: $*" >&2
    exit 1
}


cleanup() {
    rm -f "${LIST_FILE}" 2>/dev/null || true

    if [[ -n "${STAGE:-}" && -d "${STAGE}" ]]; then
        rm -rf "${STAGE}"
    fi
}


trap cleanup EXIT


run_app() {
    runuser \
        -u "${APP_USER}" \
        -- \
        "${ENV_EXEC}" \
        "$@"
}


release_python() {
    local directory="$1"
    shift

    (
        cd "${directory}"

        run_app \
            "${PYTHON}" \
            "$@"
    )
}


switch_link() {
    local target="$1"
    local temporary="${BASE}/.app-next-$$"

    rm -f "${temporary}"

    ln -s \
        "${target}" \
        "${temporary}"

    if [[ -L "${APP}" ]]; then

        mv -Tf \
            "${temporary}" \
            "${APP}"

    elif [[ ! -e "${APP}" ]]; then

        mv \
            "${temporary}" \
            "${APP}"

    else
        rm -f "${temporary}"

        die \
            "${APP} is not a symlink and still exists"
    fi
}


rollback_code() {

    section "ROLLBACK CODE"

    if [[ -z "${PREVIOUS_TARGET}" ]]; then
        echo "No previous target available."
        return 1
    fi

    echo "Previous target:"
    echo "${PREVIOUS_TARGET}"

    systemctl stop \
        "${SERVICE}" \
        2>/dev/null || true

    if [[ -L "${APP}" ]]; then
        rm -f "${APP}"
    fi

    ln -s \
        "${PREVIOUS_TARGET}" \
        "${APP}"

    systemctl start \
        "${SERVICE}"

    sleep 3

    systemctl --no-pager \
        --full \
        status "${SERVICE}" \
        || true

    echo
    echo "Code rollback completed."
    echo
    echo "NOTE:"
    echo "Database was NOT automatically restored."
    echo "Database backup:"
    echo "${DB_BACKUP}"
}


check_url() {

    local expected="$1"
    local url="$2"

    local code

    code="$(
        curl \
            -sS \
            --max-time 30 \
            -o /dev/null \
            -w '%{http_code}' \
            "${url}" \
            || true
    )"

    printf "%-3s  %s\n" \
        "${code}" \
        "${url}"

    [[ "${code}" == "${expected}" ]]
}


# ============================================================
# 1. PRE-FLIGHT
# ============================================================

section "1. PRE-FLIGHT"

[[ -f "${ARCHIVE}" ]] \
    || die "Release archive not found: ${ARCHIVE}"

[[ -f "${ENV_FILE}" ]] \
    || die "Environment file missing: ${ENV_FILE}"

[[ -x "${PYTHON}" ]] \
    || die "Python missing: ${PYTHON}"

getent passwd "${APP_USER}" >/dev/null \
    || die "User does not exist: ${APP_USER}"

mkdir -p \
    "${RELEASES}" \
    "${BACKUPS}" \
    "${BIN}"

# The application user must be able to traverse
# release and helper directories.
chown \
    root:"${APP_GROUP}" \
    "${RELEASES}" \
    "${BIN}"

chmod 750 \
    "${RELEASES}" \
    "${BIN}"

# Database backups remain root-only.
chown \
    root:root \
    "${BACKUPS}"

chmod 700 \
    "${BACKUPS}"

ARCHIVE_BYTES="$(
    stat -c '%s' "${ARCHIVE}"
)"

MAX_BYTES="$(( MAX_ARCHIVE_MB * 1024 * 1024 ))"

echo "Archive:"
ls -lh "${ARCHIVE}"

echo
echo "SHA256:"
sha256sum "${ARCHIVE}"

if (( ARCHIVE_BYTES > MAX_BYTES )); then
    die \
        "Archive is larger than ${MAX_ARCHIVE_MB} MB. Slim release policy violated."
fi


# ============================================================
# 2. VERIFY ARCHIVE
# ============================================================

section "2. VERIFY ARCHIVE"

python3 - \
    "${ARCHIVE}" <<'PY'
import sys
import tarfile
from pathlib import PurePosixPath

archive = sys.argv[1]

with tarfile.open(archive, "r:gz") as tar:

    members = tar.getmembers()

    if not members:
        raise SystemExit(
            "ERROR: archive is empty"
        )

    for member in members:

        path = PurePosixPath(
            member.name
        )

        if (
            path.is_absolute()
            or ".." in path.parts
        ):
            raise SystemExit(
                "ERROR: unsafe archive path: "
                + member.name
            )

        if (
            member.issym()
            or member.islnk()
        ):
            target = PurePosixPath(
                member.linkname
            )

            if (
                target.is_absolute()
                or ".." in target.parts
            ):
                raise SystemExit(
                    "ERROR: unsafe archive link: "
                    + member.name
                )

print(
    "Archive path validation: OK"
)
PY


tar -tzf "${ARCHIVE}" \
    > "${LIST_FILE}"

sed -n '1,30p' \
    "${LIST_FILE}"


REQUIRED_FILES=(
    "manage.py"
    "requirements.txt"
    "config/settings.py"
    "config/wsgi.py"
    "web/urls.py"
    "web/legal_views.py"
    "web/templates/web/base.html"
    "web/static/web/analytics-consent.js"
    "web/static/web/product-analytics.js"
    "web/static_version.py"
    "web/services/media.py"
    "web/services/logo_registry.py"
    "web/services/logo_audit.py"
    "web/management/__init__.py"
    "web/management/commands/__init__.py"
    "web/management/commands/audit_team_logos.py"
    "web/data/team_logo_registry.json"
    "web/data/unavailable_team_logos.json"
    "web/static/web/team-logos/26451.png"
    "web/static/web/team-logos/ATTRIBUTION.md"
    "api/urls.py"
)

for file in "${REQUIRED_FILES[@]}"
do
    grep -Fx \
        "${file}" \
        "${LIST_FILE}" \
        >/dev/null \
        || die \
            "Required runtime file missing: ${file}"
done

echo
echo "Required runtime files: OK"


FORBIDDEN_RE='^(cache|artifacts|backups|docs|datasets|research)(/|$)'

if grep -Eq \
    "${FORBIDDEN_RE}" \
    "${LIST_FILE}"
then
    echo
    echo "Forbidden release content:"
    grep -E \
        "${FORBIDDEN_RE}" \
        "${LIST_FILE}" \
        | head -30

    die \
        "Generated/research data found in production release"
fi

echo "Slim release content policy: OK"


# ============================================================
# 3. ENVIRONMENT EXECUTOR
# ============================================================

section "3. ENVIRONMENT EXECUTOR"

cat > "${ENV_EXEC}" <<'PY'
#!/usr/bin/env python3

from __future__ import annotations

import os
import sys
from pathlib import Path


ENV_FILE = Path(
    "/opt/magicscore/.env"
)


def load_environment():
    env = os.environ.copy()

    for raw in ENV_FILE.read_text().splitlines():

        line = raw.strip()

        if (
            not line
            or line.startswith("#")
            or "=" not in line
        ):
            continue

        if line.startswith("export "):
            line = line[7:].lstrip()

        key, value = line.split(
            "=",
            1,
        )

        key = key.strip()
        value = value.strip()

        if (
            len(value) >= 2
            and value[0] == value[-1]
            and value[0] in {"'", '"'}
        ):
            value = value[1:-1]

        env[key] = value

    env["PYTHONDONTWRITEBYTECODE"] = "1"

    return env


if len(sys.argv) < 2:
    raise SystemExit(
        "usage: env_exec.py COMMAND [ARG ...]"
    )


environment = load_environment()

os.execvpe(
    sys.argv[1],
    sys.argv[1:],
    environment,
)
PY

chown \
    root:"${APP_GROUP}" \
    "${ENV_EXEC}"

chmod 750 \
    "${ENV_EXEC}"

echo "Environment executor: OK"


# ============================================================
# 4. STAGE RELEASE
# ============================================================

section "4. STAGE RELEASE"

CURRENT_TARGET=""

if [[ -L "${APP}" ]]; then
    CURRENT_TARGET="$(
        readlink -f "${APP}"
    )"
fi

if [[ "${CURRENT_TARGET}" == "${FINAL}" ]]; then
    echo "Release ${HASH} is already active."
    exit 0
fi


rm -rf \
    "${STAGE}"

if [[ -d "${FINAL}" ]]; then

    if [[ "${CURRENT_TARGET}" == "${FINAL}" ]]; then
        die \
            "Cannot replace currently active release"
    fi

    rm -rf "${FINAL}"
fi


mkdir -p \
    "${STAGE}"

tar -xzf \
    "${ARCHIVE}" \
    -C "${STAGE}"

chown -R \
    "${APP_USER}:${APP_GROUP}" \
    "${STAGE}"

echo "Staged:"
du -sh "${STAGE}"


# ============================================================
# 5. DJANGO CHECK
# ============================================================

section "5. DJANGO CHECK"

release_python \
    "${STAGE}" \
    manage.py \
    check

echo "Django check: OK"

# Regenerate binary gettext catalogs in the STAGED release. The source .po
# changes with each product feature, while tracked .mo may lag behind.
# Any missing msgfmt/gettext dependency aborts staging BEFORE live cutover.
section "5B. COMPILE PRODUCT TRANSLATIONS"
release_python "${STAGE}" manage.py compilemessages --locale=en --locale=uk --verbosity=0
echo "EN/UK gettext catalogs: OK"


# ============================================================
# 6. COLLECT STATIC IN RELEASE
# ============================================================

section "6. COLLECT STATIC"

release_python \
    "${STAGE}" \
    manage.py \
    collectstatic \
    --noinput

echo
echo "Release after collectstatic:"
du -sh "${STAGE}"

# ============================================================
# PUBLIC STATICFILES FOR NGINX
# ============================================================

echo
echo "Publishing staticfiles for nginx..."

[[ -d "${STAGE}/staticfiles" ]] \
    || die "collectstatic did not create staticfiles"

# nginx runs as www-data. Allow traversal into the staged
# release and public read access only for collected staticfiles.
chmod o+x \
    "${RELEASES}" \
    "${STAGE}"

find "${STAGE}/staticfiles" \
    -type d \
    -exec chmod o+rx {} +

find "${STAGE}/staticfiles" \
    -type f \
    -exec chmod o+r {} +

runuser \
    -u www-data \
    -- \
    test -r \
    "${STAGE}/staticfiles/web/magicscore.css" \
    || die "nginx cannot read staged staticfiles"

runuser \
    -u www-data \
    -- \
    test -r \
    "${STAGE}/staticfiles/web/match-center.css" \
    || die "nginx cannot read staged match-center.css"

echo "Staticfiles readable by nginx: OK"


# ============================================================
# 7. DATABASE BACKUP
# ============================================================

section "7. DATABASE BACKUP"

mapfile -t DB_INFO < <(
    release_python \
        "${STAGE}" \
        -c '
import os
os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings",
)

import django
django.setup()

from django.conf import settings

database = settings.DATABASES["default"]

print(database["ENGINE"])
print(database["NAME"])
print(database.get("HOST", "") or "")
'
)

DB_ENGINE="${DB_INFO[0]:-}"
DB_NAME="${DB_INFO[1]:-}"
DB_HOST="${DB_INFO[2]:-}"


echo "Database engine:"
echo "${DB_ENGINE}"

echo
echo "Database:"
echo "${DB_NAME}"


if [[ "${DB_ENGINE}" != *"postgresql"* ]]; then
    die \
        "Automatic backup supports PostgreSQL only"
fi


if [[ -n "${DB_HOST}" \
      && "${DB_HOST}" != "localhost" \
      && "${DB_HOST}" != "127.0.0.1" ]]
then
    die \
        "Remote PostgreSQL detected. Refusing unsafe automatic backup."
fi


runuser \
    -u postgres \
    -- \
    pg_dump \
    --format=custom \
    "${DB_NAME}" \
    > "${DB_BACKUP}"


chmod 600 \
    "${DB_BACKUP}"


[[ -s "${DB_BACKUP}" ]] \
    || die "Database backup is empty"


ls -lh \
    "${DB_BACKUP}"


# ============================================================
# 8. NGINX PRE-CHECK
# ============================================================

section "8. NGINX PRE-CHECK"

nginx -t

echo "Nginx configuration: OK"


# ============================================================
# 9. FINALIZE RELEASE DIRECTORY
# ============================================================

section "9. FINALIZE RELEASE"

mv \
    "${STAGE}" \
    "${FINAL}"

STAGE=""

chown -R \
    "${APP_USER}:${APP_GROUP}" \
    "${FINAL}"

echo "Release:"
echo "${FINAL}"

du -sh \
    "${FINAL}"


# ============================================================
# 10. STOP WEB
# ============================================================

section "10. STOP WEB"

systemctl stop \
    "${SERVICE}"

echo "Gunicorn stopped."


# ============================================================
# 11. MIGRATIONS
# ============================================================

section "11. MIGRATIONS"

if ! release_python \
    "${FINAL}" \
    manage.py \
    migrate \
    --noinput
then

    echo
    echo "Migration failed."
    echo "Old application has NOT been replaced."

    systemctl start \
        "${SERVICE}" \
        || true

    exit 1
fi


release_python \
    "${FINAL}" \
    manage.py \
    showmigrations \
    api

echo "Migrations: OK"


# ============================================================
# 12. CLEAN CUTOVER
# ============================================================

section "12. CLEAN CUTOVER"


if [[ -L "${APP}" ]]; then

    PREVIOUS_TARGET="$(
        readlink -f "${APP}"
    )"

    echo "Previous release:"
    echo "${PREVIOUS_TARGET}"


elif [[ -d "${APP}" ]]; then

    PREVIOUS_TARGET="${BASE}/quarantine-app-${STAMP}"

    echo "Converting legacy app directory to release symlink."
    echo
    echo "Legacy application moved to:"
    echo "${PREVIOUS_TARGET}"

    mv \
        "${APP}" \
        "${PREVIOUS_TARGET}"

else

    PREVIOUS_TARGET=""

fi


switch_link \
    "${FINAL}"

CUTOVER_DONE=1

echo
echo "Current application:"
ls -ld \
    "${APP}"

echo
readlink -f \
    "${APP}"


# ============================================================
# 13. START WEB
# ============================================================

section "13. START WEB"

if ! systemctl start \
    "${SERVICE}"
then

    rollback_code
    exit 1
fi


READY=0

for attempt in $(seq 1 20)
do

    if systemctl is-active \
        --quiet \
        "${SERVICE}"
    then

        CODE="$(
            curl \
                -sS \
                --max-time 5 \
                -H 'Host: magicscore.pro' \
                -H 'X-Forwarded-Proto: https' \
                -o /dev/null \
                -w '%{http_code}' \
                http://127.0.0.1:8001/ \
                || true
        )"

        if [[ "${CODE}" == "200" ]]; then
            READY=1
            break
        fi
    fi

    sleep 1
done


if [[ "${READY}" != "1" ]]; then

    echo "Gunicorn readiness check failed."

    journalctl \
        -u "${SERVICE}" \
        -n 100 \
        --no-pager \
        || true

    rollback_code
    exit 1
fi


systemctl \
    --no-pager \
    --full \
    status "${SERVICE}"


# ============================================================
# 14. NGINX
# ============================================================

section "14. NGINX"

nginx -t

systemctl reload nginx

echo "Nginx reload: OK"


# ============================================================
# 15. PUBLIC SMOKE
# ============================================================

section "15. PUBLIC SMOKE"

SMOKE_FAILED=0


check_url \
    200 \
    "https://magicscore.pro/" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/api/v1/home" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/privacy/" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/cookies/" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/robots.txt" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/sitemap.xml" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/sitemap-teams-1.xml" \
    || SMOKE_FAILED=1

check_url \
    200 \
    "https://magicscore.pro/sitemap-matches-1.xml" \
    || SMOKE_FAILED=1

check_url \
    410 \
    "https://magicscore.pro/article/old-health-post/" \
    || SMOKE_FAILED=1


if [[ "${SMOKE_FAILED}" != "0" ]]; then

    echo
    echo "PUBLIC SMOKE FAILED."

    rollback_code
    exit 1
fi


echo
echo "Public smoke: OK"


# ============================================================
# 16. RECORD RELEASE
# ============================================================

section "16. RECORD RELEASE"

MARKER_TMP="${BASE}/.DEPLOYED_RELEASE.$$"

printf '%s\n' \
    "${HASH}" \
    > "${MARKER_TMP}"

mv \
    "${MARKER_TMP}" \
    "${BASE}/DEPLOYED_RELEASE"

echo "Active release:"
cat \
    "${BASE}/DEPLOYED_RELEASE"


# ============================================================
# 17. UPDATE DEPLOYER
# ============================================================

section "17. UPDATE DEPLOYER"

DEPLOYER_SOURCE="${FINAL}/deploy/magicscore_release_deploy.sh"

if [[ -f "${DEPLOYER_SOURCE}" ]]; then

    install \
        -o root \
        -g root \
        -m 750 \
        "${DEPLOYER_SOURCE}" \
        "${BIN}/deploy_magicscore.sh"

    echo "Server deployer updated."

else

    echo "No versioned deployer in release."
fi


# ============================================================
# 18. RELEASE RETENTION
# ============================================================

section "18. RELEASE RETENTION"

CURRENT_TARGET="$(
    readlink -f "${APP}"
)"

mapfile -t RELEASE_DIRS < <(
    find "${RELEASES}" \
        -mindepth 1 \
        -maxdepth 1 \
        -type d \
        -printf '%T@ %p\n' \
        | sort -nr \
        | cut -d' ' -f2-
)

COUNT=0

for directory in "${RELEASE_DIRS[@]}"
do

    name="$(
        basename "${directory}"
    )"

    if ! [[ "${name}" =~ ^[0-9a-f]{7,40}$ ]]; then
        continue
    fi

    COUNT=$((COUNT + 1))

    if (( COUNT <= KEEP_RELEASES )); then
        continue
    fi

    if [[ "${directory}" == "${CURRENT_TARGET}" ]]; then
        continue
    fi

    echo "Removing old release:"
    echo "${directory}"

    rm -rf \
        "${directory}"
done


# ============================================================
# 19. DB BACKUP RETENTION
# ============================================================

section "19. DB BACKUP RETENTION"

mapfile -t DB_BACKUPS < <(
    find "${BACKUPS}" \
        -maxdepth 1 \
        -type f \
        -name 'db_*.dump' \
        -printf '%T@ %p\n' \
        | sort -nr \
        | cut -d' ' -f2-
)

COUNT=0

for backup in "${DB_BACKUPS[@]}"
do

    COUNT=$((COUNT + 1))

    if (( COUNT <= KEEP_DB_BACKUPS )); then
        continue
    fi

    echo "Removing old DB backup:"
    echo "${backup}"

    rm -f \
        "${backup}"
done


# ============================================================
# 20. FINISH
# ============================================================

section "DEPLOY COMPLETE"

echo "Release hash:"
echo "${HASH}"

echo
echo "Current app:"
readlink -f \
    "${APP}"

echo
echo "Release size:"
du -sh \
    "${FINAL}"

echo
echo "Database backup:"
ls -lh \
    "${DB_BACKUP}"

echo
echo "Application path:"
ls -ld \
    "${APP}"

echo
echo "NOTE:"
echo "No overlay installation was used."
echo "Every future deployment gets a clean release directory."


rm -f \
    "${ARCHIVE}" \
    2>/dev/null || true
