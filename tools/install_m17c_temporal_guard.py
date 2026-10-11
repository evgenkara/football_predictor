#!/usr/bin/env python3
"""Strict local M17C temporal quarantine patch. Does not alter any JSONL data.

Run from project root:
    python tools/install_m17c_temporal_guard.py --check
    python tools/install_m17c_temporal_guard.py --apply
"""
from __future__ import annotations

import argparse
import ast
import difflib
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import stat
import tempfile

SERVICE = Path("predictions/services/model_arena/m17c_btts_decisiveness_shadow.py")
SETTLE = Path("predictions/management/commands/settle_magicscore_m17c_shadow.py")
REPORT = Path("predictions/management/commands/report_magicscore_m17c_shadow.py")
TAG = "M17C_TEMPORAL_QUARANTINE_V1"

NEW_LOADER = '''def checked_settlements(
    root=ROOT,
    candidates=None,
    freeze=None,
    digest=None,
    return_quarantine=False,
):
    """Validate all rows; quarantine only the exact temporal violation.

    All other integrity failures remain fatal, including duplicates, orphans,
    mismatched signatures, scores and outcomes. The original append-only
    settlement journal is never edited.

    M17C_TEMPORAL_QUARANTINE_V1
    """
    if candidates is None or freeze is None or digest is None:
        candidates, freeze, digest = checked_candidates(root)

    candidates_by_match = {
        int(row["match_id"]): row for row in candidates
    }
    rows = read_jsonl(Path(root) / SETTLEMENTS)
    seen = set()
    valid = []
    quarantined = []

    for row in rows:
        match_id = int(row["match_id"])
        if match_id in seen:
            raise RuntimeError(f"duplicate M17C settlement {match_id}")
        seen.add(match_id)

        candidate = candidates_by_match.get(match_id)
        if candidate is None:
            raise RuntimeError(f"orphan M17C settlement {match_id}")

        try:
            validate_settlement(row, candidate, freeze, digest)
        except RuntimeError as exc:
            if str(exc) != f"settlement before kickoff {match_id}":
                raise
            quarantined.append(row)
        else:
            valid.append(row)

    if return_quarantine:
        return valid, quarantined
    return valid
'''


def once(text: str, needle: str, repl: str, path: Path) -> str:
    hits = text.count(needle)
    if hits != 1:
        raise RuntimeError(f"{path}: expected exactly 1 anchor; found {hits}: {needle[:95]!r}")
    return text.replace(needle, repl, 1)


def changes_service(text: str) -> str:
    if TAG in text:
        raise RuntimeError(f"{SERVICE}: patch already installed")
    start = text.find("def checked_settlements(\n")
    end = text.find("\ndef auc_binary(\n", start)
    if start < 0 or end < 0:
        raise RuntimeError("M17C loader bounds missing. No writes.")
    old = text[start:end]
    if "validate_settlement(" not in old or "return rows" not in old:
        raise RuntimeError("M17C loader structure changed. No writes.")
    return text[:start] + NEW_LOADER + text[end:]


def changes_settle(text: str) -> str:
    path = SETTLE
    text = once(text, "    utcnow,\n    checked_settlements,", "    utcnow,\n    aware,\n    checked_settlements,", path)
    text = once(
        text,
        '''        existing = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
        )''',
        '''        existing, quarantined = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
            return_quarantine=True,
        )''',
        path,
    )
    text = once(text, "            for row in existing\n", "            for row in (existing + quarantined)\n", path)
    text = once(text, "        new_rows = []\n        pending = 0\n", "        new_rows = []\n        pending = 0\n        temporal_source_skipped = 0\n", path)
    text = once(
        text,
        '''            home_goals = int(
                source[
                    "home_goals"
                ]
            )''',
        '''            # M17C_TEMPORAL_QUARANTINE_V1: validate original M13
            # settlement time, not a fresh copy-time timestamp.
            source_time = aware(source["settled_at"])
            candidate_kickoff = aware(candidate["kickoff"])
            if not (candidate_kickoff <= source_time <= now):
                temporal_source_skipped += 1
                pending += 1
                self.stdout.write(
                    f"TEMPORAL_INVALID M13 source excluded: {match_id}"
                )
                continue

            home_goals = int(
                source[
                    "home_goals"
                ]
            )''',
        path,
    )
    return text


def changes_report(text: str) -> str:
    path = REPORT
    text = once(
        text,
        '''        settlements = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
        )''',
        '''        settlements, temporal_quarantine = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
            return_quarantine=True,
        )''',
        path,
    )
    text = once(
        text,
        '''        self.stdout.write(
            f"Pending: {len(candidates)-len(settlements)}"
        )''',
        '''        self.stdout.write(
            f"Pending: {len(candidates)-len(settlements)-len(temporal_quarantine)}"
        )
        self.stdout.write(
            f"TEMPORAL_INVALID excluded: {len(temporal_quarantine)}"
        )
        if temporal_quarantine:
            self.stdout.write(
                "TEMPORAL_INVALID match IDs: "
                + ", ".join(str(r["match_id"]) for r in temporal_quarantine)
            )''',
        path,
    )
    return text


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true", help="Show proposed changes; write nothing")
    group.add_argument("--apply", action="store_true", help="Write patched files and backups")
    args = parser.parse_args()

    builders = [(SERVICE, changes_service), (SETTLE, changes_settle), (REPORT, changes_report)]
    originals = {}
    updated = {}
    for path, builder in builders:
        if not path.is_file():
            raise RuntimeError(f"File missing: {path}")
        before = path.read_text(encoding="utf-8")
        after = builder(before)
        ast.parse(after, filename=str(path))
        originals[path] = before
        updated[path] = after

    if args.check:
        for path in originals:
            print(f"===== {path} =====")
            diff = difflib.unified_diff(
                originals[path].splitlines(), updated[path].splitlines(),
                fromfile=str(path) + ":old", tofile=str(path) + ":new", lineterm="",
            )
            for line in diff:
                print(line)
        print("CHECK OK: three patches validated, no files changed")
        return

    # All checks have passed before the first write.
    backup_dir = Path("/tmp") / ("m17c_temporal_guard_" + datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f"))
    backup_dir.mkdir(mode=0o700)
    stage = {}
    try:
        for path in originals:
            if path.read_text(encoding="utf-8") != originals[path]:
                raise RuntimeError(f"File changed during patch preparation: {path}")
            backup = backup_dir / path.name
            shutil.copy2(path, backup)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent,
                prefix=".m17c_temporal_", delete=False
            ) as f:
                f.write(updated[path])
                tmp = Path(f.name)
            os.chmod(tmp, stat.S_IMODE(path.stat().st_mode))
            stage[path] = tmp

        replaced = []
        try:
            for path, tmp in stage.items():
                os.replace(tmp, path)
                replaced.append(path)
        except BaseException:
            for path in replaced:
                shutil.copy2(backup_dir / path.name, path)
            raise
    finally:
        for tmp in stage.values():
            tmp.unlink(missing_ok=True)

    print("PATCH OK: M17C temporal quarantine installed")
    print("Backups:", backup_dir)
    print("No M13/M17C JSONL files, freeze policies or historical results were modified")


if __name__ == "__main__":
    main()
