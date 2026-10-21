#!/usr/bin/env bash
# One offline test gate, local read-only report, safe two-tree quota rotation.
set -Eeuo pipefail
umask 077
ROOT=/data/projects/football_predictor
ARCH=/data/projects/football_predictor_full_archive
PY="$ROOT/.venv/bin/python"
Q=data_collector/api_football/quota.py
LIVE=magicscore-match-center-sync.timer
MC=magicscore-match-center-sync.service
WORKER=magicscore-full-archive@api_football.service
REPORT=magicscore-provider-daily-report
EXPECTED="${MAGICSCORE_DAILY_REPORT_EXPECTED_SHA:-}"
[[ "$EXPECTED" =~ ^[0-9a-f]{40}$ ]] && test -x "$PY" && test -f "$ROOT/.env"
TMP=$(mktemp -d /tmp/magicscore-daily-report.XXXXXXXX)
WT="$TMP/wt"
CUTOVER=0
WAS_ACTIVE=0
if systemctl is-active --quiet "$WORKER"; then WAS_ACTIVE=1; fi
cleanup() {
  rc=$?
  trap - EXIT
  if ((rc != 0 && CUTOVER)); then
    echo "ROLLBACK: restoring original quota source and services" >&2
    cp -p "$TMP/root.bak" "$ROOT/$Q" || :
    cp -p "$TMP/archive.bak" "$ARCH/$Q" || :
    rm -f "$ROOT/data_collector/api_football/quota_daily_archive.py" \
      "$ARCH/data_collector/api_football/quota_daily_archive.py" \
      "$ARCH/provider_data/services/collection_daily_report.py" \
      "$ARCH/provider_data/management/commands/send_collection_telegram_report.py" || :
    sudo systemctl disable --now "$REPORT.timer" >/dev/null 2>&1 || :
    sudo rm -f "/etc/systemd/system/$REPORT.timer" \
      "/etc/systemd/system/$REPORT.service" || :
    sudo systemctl daemon-reload || :
    if ((WAS_ACTIVE)); then sudo systemctl start "$WORKER" || :; fi
    sudo systemctl start "$LIVE" || :
  fi
  if test -d "$WT"; then git -C "$ROOT" worktree remove --force "$WT" >/dev/null 2>&1 || :; fi
  rm -rf "$TMP"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT TERM

echo "===== 1. PINNED GITHUB CODE ====="
git -C "$ROOT" fetch origin refs/pull/139/head
test "$(git -C "$ROOT" rev-parse FETCH_HEAD)" = "$EXPECTED"
git -C "$ROOT" worktree add --detach "$WT" "$EXPECTED" >/dev/null
ln -s "$ROOT/.env" "$WT/.env"

echo "===== 2. ONE DJANGO TEST GATE (HTTP=0) ====="
(cd "$WT"; "$PY" -B manage.py test \
  data_collector.tests.test_quota_daily_archive \
  provider_data.test_collection_daily_report --noinput)
echo "REPORT_TESTS=PASS"

echo "===== 3. STAGE READ-ONLY BEFORE CUTOVER ====="
# Confirm existing technical bot credentials without sending a message.
(cd "$WT"; "$PY" -B manage.py shell -c '
from data_collector.notifications.telegram import TelegramNotifier
n=TelegramNotifier()
if not n.enabled:
    raise SystemExit("TECH_TELEGRAM_NOT_CONFIGURED")
print("TECH_TELEGRAM_CONFIG=PASS")
')
"$PY" -B - "$ROOT" "$ARCH" "$TMP" <<'PYCODE'
import ast, hashlib, pathlib, sys
root, arch, temp = map(pathlib.Path, sys.argv[1:])
for name, base in (("root", root), ("archive", arch)):
    current = (base / "data_collector/api_football/quota.py").read_text()
    marker = "            if state['day'] < day:\n"
    if current.count(marker) != 1 or "archive_closed_day(self.path, state)" in current:
        raise SystemExit("UNRECOGNIZED_QUOTA_SOURCE: " + name)
    hook = (
        marker
        + "                try:\n"
        + "                    from .quota_daily_archive import archive_closed_day\n"
        + "                    archive_closed_day(self.path, state)\n"
        + "                except OSError:\n"
        + "                    import logging\n"
        + "                    logging.getLogger(__name__).warning(\n"
        + '                        "API-Football daily snapshot unavailable"\n'
        + "                    )\n"
    )
    updated = current.replace(marker, hook, 1)
    ast.parse(updated)
    (temp / (name + ".stage")).write_text(updated)
    (temp / (name + ".sha")).write_text(
        hashlib.sha256(current.encode()).hexdigest())
    print("STAGED_QUOTA="+name)
PYCODE
for base in "$ROOT" "$ARCH"; do
  test ! -e "$base/data_collector/api_football/quota_daily_archive.py"
done
test ! -e "$ARCH/provider_data/services/collection_daily_report.py"
test ! -e "$ARCH/provider_data/management/commands/send_collection_telegram_report.py"
test ! -e "/etc/systemd/system/$REPORT.timer"
test ! -e "/etc/systemd/system/$REPORT.service"
bash -n "$WT/scripts/install_daily_provider_report.sh"
systemd-analyze calendar '*-*-* 09:00:00 Europe/Kyiv' >/dev/null
cp -p "$ROOT/$Q" "$TMP/root.bak"
cp -p "$ARCH/$Q" "$TMP/archive.bak"
echo "REPORT_PREFLIGHT=PASS"

echo "===== 4. LOCAL CUTOVER WITH ROLLBACK ====="
CUTOVER=1
sudo systemctl stop "$LIVE"
sudo systemctl stop "$MC"
if ((WAS_ACTIVE)); then sudo systemctl stop "$WORKER"; fi
"$PY" -B - "$ROOT" "$ARCH" "$TMP" <<'PYCODE'
import hashlib, pathlib, sys
root, arch, temp = map(pathlib.Path, sys.argv[1:])
for name, base in (("root", root), ("archive", arch)):
    actual = (base / "data_collector/api_football/quota.py").read_bytes()
    expected = (temp / (name + ".sha")).read_text()
    if hashlib.sha256(actual).hexdigest() != expected:
        raise SystemExit("QUOTA_CHANGED_DURING_CUTOVER: " + name)
PYCODE
for name in root archive; do
  if [[ "$name" == root ]]; then base="$ROOT"; else base="$ARCH"; fi
  install -m 0644 "$TMP/$name.stage" "$base/$Q"
  install -m 0644 "$WT/data_collector/api_football/quota_daily_archive.py" \
    "$base/data_collector/api_football/quota_daily_archive.py"
done
install -m 0644 "$WT/provider_data/services/collection_daily_report.py" \
  "$ARCH/provider_data/services/collection_daily_report.py"
install -m 0644 "$WT/provider_data/management/commands/send_collection_telegram_report.py" \
  "$ARCH/provider_data/management/commands/send_collection_telegram_report.py"
"$PY" -B -m py_compile \
  "$ROOT/$Q" "$ARCH/$Q" \
  "$ARCH/provider_data/services/collection_daily_report.py" \
  "$ARCH/provider_data/management/commands/send_collection_telegram_report.py"
sudo install -m 0644 "$WT/deploy/systemd/$REPORT.service" "/etc/systemd/system/$REPORT.service"
sudo install -m 0644 "$WT/deploy/systemd/$REPORT.timer" "/etc/systemd/system/$REPORT.timer"
sudo systemctl daemon-reload
if ((WAS_ACTIVE)); then sudo systemctl start "$WORKER"; fi
sudo systemctl start "$LIVE"
systemctl is-active --quiet "$LIVE"
if ((WAS_ACTIVE)); then systemctl is-active --quiet "$WORKER"; fi

echo "===== 5. HTTP-FREE PREVIEW ====="
(cd "$ARCH"; MAGICSCORE_COLLECTOR_ROOT="$ROOT" \
 API_FOOTBALL_QUOTA_LEDGER="$ROOT/logs/api_football_quota.json" \
 "$PY" -B manage.py send_collection_telegram_report --dry-run | head -75)

echo "===== 6. ENABLE 09:00 EUROPE/KYIV TECH TELEGRAM ====="
sudo systemctl enable --now "$REPORT.timer"
systemctl is-active --quiet "$REPORT.timer"
systemctl list-timers "$REPORT.timer" --no-pager
# An actual Telegram acknowledgement now is better than discovering a
# missing chat permission at 09:00 tomorrow. Does not call football APIs.
"$PY" -B - <<'PYCODE'
from dotenv import load_dotenv
load_dotenv("/data/projects/football_predictor/.env")
from data_collector.notifications.telegram import TelegramNotifier
bot = TelegramNotifier()
if not bot.send(
    "✅ Magicscore: ежедневный технический отчёт по сбору источников "
    "включён. Каждый день в 09:00 по Киеву за завершённые UTC-сутки. "
    "LIVE и квоты не изменены."
):
    raise SystemExit("TECH_TELEGRAM_TEST_SEND_FAILED")
print("TECH_TELEGRAM_TEST_SEND=PASS")
PYCODE
echo "DAILY_TELEGRAM_REPORT=INSTALLED REPORT_PROVIDER_HTTP=0 EXISTING_WORKERS=RESUMED VPS_CODE=UNCHANGED"
