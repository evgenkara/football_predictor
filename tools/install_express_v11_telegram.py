"""Guarded installer for audited technical-bot files. Run from repo root.

Only edits two existing files and one existing cycle. Never touches frozen research.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

CONTROL_SHA = "7096d68b24081d3fadb022eee89bced724ae74490f2d2a8755c0a65f14582a1a"
TEST_SHA = "58502b8d3b5a775bfcaf69037edd6e3876a03e04eca16cf7998f6a1bff9804dd"
CONTROL = Path("data_collector/services/telegram_control.py")
TEST = Path("tests/safe/test_telegram_control.py")
CYCLE = Path("scripts/magicscore_candidate_outcome_v2_cycle.sh")
NEW = (
    Path("data_collector/services/express_v11_telegram.py"),
    Path("data_collector/management/commands/notify_magicscore_express_router_v11.py"),
    Path("tests/safe/test_express_v11_telegram.py"),
)


def replace_once(source, old, new, path):
    if source.count(old) != 1:
        raise SystemExit(f"STOP: unexpected {path} structure. No files changed.")
    return source.replace(old, new, 1)


def main():
    for path in (CONTROL, TEST, CYCLE, *NEW):
        if not path.is_file():
            raise SystemExit(f"STOP: missing file {path}")

    # Don't silently overwrite newer local Telegram work since the audit.
    for path, sha in ((CONTROL, CONTROL_SHA), (TEST, TEST_SHA)):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != sha:
            raise SystemExit(f"STOP: {path} changed since uploaded audit (or already patched). Review before retry.")

    ctrl = CONTROL.read_text(encoding="utf-8")
    ctrl = replace_once(ctrl, 'import logging\n', 'import json\nimport logging\n', CONTROL)
    ctrl = replace_once(ctrl,
        'from data_collector.services.magicscore_strategy_audits import AUDITS, run_audit\n',
        'from data_collector.services.magicscore_strategy_audits import AUDITS, run_audit\n'
        'from data_collector.services.express_v11_telegram import format_report\n'
        'from predictions.services.model_arena.express_router_v11 import REPORT_JSON as EXPRESS_V11_REPORT_JSON\n',
        CONTROL)
    ctrl = replace_once(ctrl,
        '    ("markets", "OU25/BTTS Predictability"),\n',
        '    ("markets", "OU25/BTTS Predictability"),\n'
        '    ("express", "Express v1.1 prospective"),\n', CONTROL)
    ctrl = replace_once(ctrl,
        '        "report_magicscore_express_router_v1",\n',
        '        "report_magicscore_express_router_v1",\n'
        '        "report_magicscore_express_router_v11",\n', CONTROL)
    marker = 'def _telegram_units(text):\n'
    builder = '''def build_express_v11_report():
    """Recompute frozen v1.1 research report, then format its verified JSON."""
    call_command(
        "report_magicscore_express_router_v11",
        stdout=StringIO(), stderr=StringIO(), verbosity=0,
    )
    payload = json.loads(EXPRESS_V11_REPORT_JSON.read_text(encoding="utf-8"))
    return format_report(payload)


'''
    ctrl = replace_once(ctrl, marker, builder + marker, CONTROL)
    marker = '''        elif command == "/predictions":
'''
    new = '''        elif command == "/express":
            report = build_express_v11_report()
            if not send_text_chunks(self.notifier, report):
                self.notifier.send(
                    "Express v1.1 delivery failed. Please try again later."
                )

'''
    ctrl = replace_once(ctrl, marker, new + marker, CONTROL)

    test = TEST.read_text(encoding="utf-8")
    test = replace_once(test,
        '    build_markets_report,\n',
        '    build_markets_report,\n    build_express_v11_report,\n', TEST)
    test = replace_once(test,
        '"help", "status", "screen", "report", "arena", "m17", "markets", "stats", "growth", "plans",',
        '"help", "status", "screen", "report", "arena", "m17", "markets", "express", "stats", "growth", "plans",', TEST)
    test = replace_once(test,
        '                "report_magicscore_express_router_v1",\n',
        '                "report_magicscore_express_router_v1",\n'
        '                "report_magicscore_express_router_v11",\n', TEST)
    test = replace_once(test,
        '    def test_arena_long_report_is_split_safely(self):\n',
        '''    def test_express_command_uses_fixed_builder(self):
        with patch(CONTROL + "build_express_v11_report", return_value="SHADOW") as builder, \\
             patch(CONTROL + "send_text_chunks", return_value=True) as sender:
            self.bot.handle_update(update("/express"))
        builder.assert_called_once_with()
        sender.assert_called_once_with(self.notifier, "SHADOW")

    def test_express_builder_refreshes_official_report(self):
        report = {"experiment": "express_router_v1_1", "performance": {},
                  "strategies": {}}
        with patch(CONTROL + "call_command") as command, \\
             patch(CONTROL + "json.loads", return_value=report), \\
             patch(CONTROL + "format_report", return_value="STATUS") as render, \\
             patch(CONTROL + "EXPRESS_V11_REPORT_JSON") as path:
            path.read_text.return_value = "{}"
            self.assertEqual(build_express_v11_report(), "STATUS")
        self.assertEqual(command.call_args.args[0],
                         "report_magicscore_express_router_v11")
        render.assert_called_once_with(report)

    def test_arena_long_report_is_split_safely(self):
''', TEST)

    cycle = CYCLE.read_text(encoding="utf-8")
    existing = ["collect_magicscore_express_router_v11" in cycle,
                "settle_magicscore_express_router_v11" in cycle,
                "report_magicscore_express_router_v11" in cycle]
    if any(existing) and not all(existing):
        raise SystemExit("STOP: partial v1.1 integration found; do not modify cycle")
    # The user may not yet have applied the earlier 3-command integration.
    # In that case insert all three v1.1 hooks against verified v1 anchors.
    if not any(existing):
        cycle = replace_once(cycle,
            'if ! "$PYTHON" manage.py collect_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 collection failed; cycle remains valid." >&2\nfi\n',
            'if ! "$PYTHON" manage.py collect_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 collection failed; cycle remains valid." >&2\nfi\n'
            '\necho "===== EXPRESS ROUTER v1.1 COLLECT ====="\n'
            'if ! "$PYTHON" manage.py collect_magicscore_express_router_v11; then\n'
            '  echo "WARNING: Express Router v1.1 collection failed; cycle remains valid." >&2\nfi\n', CYCLE)
        cycle = replace_once(cycle,
            'if ! "$PYTHON" manage.py settle_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 settlement failed; cycle remains valid." >&2\nfi\n',
            'if ! "$PYTHON" manage.py settle_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 settlement failed; cycle remains valid." >&2\nfi\n'
            '\necho "===== EXPRESS ROUTER v1.1 SETTLE ====="\n'
            'if ! "$PYTHON" manage.py settle_magicscore_express_router_v11; then\n'
            '  echo "WARNING: Express Router v1.1 settlement failed; cycle remains valid." >&2\nfi\n', CYCLE)
        cycle = replace_once(cycle,
            'if ! "$PYTHON" manage.py report_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 report failed; cycle remains valid." >&2\nfi\n',
            'if ! "$PYTHON" manage.py report_magicscore_express_router_v1; then\n'
            '  echo "WARNING: Express Router v1 report failed; cycle remains valid." >&2\nfi\n'
            '\necho "===== EXPRESS ROUTER v1.1 REPORT ====="\n'
            'if ! "$PYTHON" manage.py report_magicscore_express_router_v11; then\n'
            '  echo "WARNING: Express Router v1.1 report failed; cycle remains valid." >&2\nfi\n', CYCLE)
    old = '''if ! "$PYTHON" manage.py report_magicscore_express_router_v11; then
  echo "WARNING: Express Router v1.1 report failed; cycle remains valid." >&2
fi
'''
    new = '''if ! "$PYTHON" manage.py report_magicscore_express_router_v11; then
  echo "WARNING: Express Router v1.1 report failed; cycle remains valid." >&2
else
  echo "===== EXPRESS ROUTER v1.1 TELEGRAM NOTIFY ====="
  if ! "$PYTHON" manage.py notify_magicscore_express_router_v11; then
    echo "WARNING: Express Router v1.1 Telegram notification failed; cycle remains valid." >&2
  fi
fi
'''
    cycle = replace_once(cycle, old, new, CYCLE)
    subprocess.run(["bash", "-n"], input=cycle, text=True, check=True)
    compile(ctrl, str(CONTROL), "exec")
    compile(test, str(TEST), "exec")

    backup = Path("/tmp/magicscore_express_telegram_backup") / datetime.now().strftime("%Y%m%d_%H%M%S")
    backup.mkdir(parents=True, exist_ok=False)
    for path in (CONTROL, TEST, CYCLE):
        dest = backup / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    for path, text in ((CONTROL, ctrl), (TEST, test), (CYCLE, cycle)):
        staging = path.with_name(path.name + f".{os.getpid()}.new")
        try:
            staging.write_text(text, encoding="utf-8")
            shutil.copymode(path, staging)
            os.replace(staging, path)
        finally:
            staging.unlink(missing_ok=True)
    print("EXPRESS v1.1 TELEGRAM PATCH INSTALLED")
    print("Backup:", backup)
    print("Changed:", CONTROL, TEST, CYCLE)


if __name__ == "__main__":
    main()
