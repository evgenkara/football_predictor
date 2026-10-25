#!/usr/bin/env bash
# Offline pre-deploy verification in a detached, disposable git worktree.
# No provider HTTP, no service restarts, no VPS writes, no production data writes.
set -Eeuo pipefail
umask 077
ROOT="${MAGICSCORE_SOURCE_ROOT:-/data/projects/football_predictor}"
PY="${MAGICSCORE_PYTHON:-$ROOT/.venv/bin/python}"
[[ -x "$PY" && -f "$ROOT/.env" ]] || {
  echo "STOP: missing local .venv or .env" >&2; exit 1;
}

git -C "$ROOT" fetch --no-tags origin refs/pull/181/head
SHA="$(git -C "$ROOT" rev-parse FETCH_HEAD)"
if [[ -n "${MAGICSCORE_EXPECTED_SHA:-}" && "$SHA" != "$MAGICSCORE_EXPECTED_SHA" ]]; then
  echo "STOP: PR SHA changed since review: $SHA" >&2; exit 1;
fi
WORK="$(mktemp -d /tmp/magicscore-standing-gate.XXXXXXXX)"
cleanup() {
  git -C "$ROOT" worktree remove --force "$WORK" >/dev/null 2>&1 || :
  [[ ! -e "$WORK" ]] || rm -rf -- "$WORK"
}
trap cleanup EXIT

git -C "$ROOT" worktree add --detach "$WORK" "$SHA"
ln -s "$ROOT/.env" "$WORK/.env"
cd "$WORK"

echo "===== CODE/SHELL SYNTAX ====="
"$PY" -B -m compileall -q \
  data_collector/management/commands/sync_magicscore_standings.py \
  predictions/services/product_sync.py \
  web/management/commands/refresh_pfl_first_standings.py \
  web/management/commands/refresh_pfl_postmatch_standings.py \
  web/services/match_center.py
bash -n scripts/magicscore_postmatch_standings_sync.sh \
  scripts/magicscore_live_delta_push.sh scripts/build_web_only_candidate.sh

echo "===== ONE DJANGO TEST GATE (isolated test database; no provider HTTP) ====="
"$PY" -B manage.py test \
  data_collector.tests.test_postmatch_standings \
  predictions.test_live_delta_sync \
  web.test_postmatch_pfl_standings \
  web.test_match_center \
  web.test_ukraine_league_groups_i18n \
  --noinput

echo "STANDINGS FT GATE: PASS; SHA=$SHA; no production deploy performed"
