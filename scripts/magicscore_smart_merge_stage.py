"""Safely stage the smart-governor patch across both installed worktrees.

No writes to installed code. The only special-case resolution is the exact
obsolete PR136 LIVE reserve override; all other overlaps fail closed.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

FILES = (
    ("root", "data_collector/api_football/quota.py"),
    ("root", "data_collector/api_football/paid_quota_policy.py"),
    ("root", "data_collector/api_football/live_all_service.py"),
    ("root", "scripts/magicscore_match_center_sync.sh"),
    ("archive", "data_collector/api_football/quota.py"),
    ("archive", "data_collector/api_football/paid_quota_policy.py"),
    ("archive", "provider_data/archive_budget.py"),
    ("archive", "provider_data/archive_runner.py"),
)
PR136_PREFIX = (
    '            if (\n'
    '                paid_floor is not None\n'
    '                and self.consumer == "match_center"\n'
    '                and state["remaining"] <= paid_floor\n'
    '            ):\n'
)

def git(worktree, *args):
    return subprocess.run(
        ["git", "-C", str(worktree), *args], check=True, capture_output=True,
    ).stdout

def normalize(rel, data):
    if rel != "data_collector/api_football/quota.py":
        return data, "standard"
    src = data.decode()
    if PR136_PREFIX not in src:
        return data, "standard"
    if src.count(PR136_PREFIX) != 1:
        raise ValueError("Unexpected repeated PR136 quota override")
    pos = src.index(PR136_PREFIX)
    end = src.find("            if paid_floor is not None:\n", pos + len(PR136_PREFIX))
    if end < 0:
        raise ValueError("Unknown PR136 quota block end")
    block = src[pos:end]
    # Do not silently discard any unrelated custom code inside this block.
    # Reconciliation is permitted only for the *exact* historical PR136 edit.
    expected_pr136 = "            if (\n                paid_floor is not None\n                and self.consumer == \"match_center\"\n                and state[\"remaining\"] <= paid_floor\n            ):\n                # Match Center owns an already-capped 10k daily share. If\n                # upstream remaining fell below the sum of promised shares,\n                # restore LIVE service from the still-unused *player* reserve.\n                # Keep calendar, legacy/odds and the full paid safety buffer.\n                # Do not touch provider /status verification, anomaly hold,\n                # actual upstream remaining or the per-consumer daily cap.\n                paid_floor = paid_shared_floor(\n                    state,\n                    exempt=self.consumer,\n                    protect_players=False,\n                )\n"
    if block != expected_pr136:
        raise ValueError("Local LIVE override differs from exact PR136; refusing merge")
    return (src[:pos] + src[end:]).encode(), "PR136_reconciled"

def merge(local, base, target, parent):
    if local == target:
        return target
    for name, data in (("local", local), ("base", base), ("target", target)):
        (parent / name).write_bytes(data)
    result = subprocess.run(
        ["git", "merge-file", "-p",
         str(parent / "local"), str(parent / "base"), str(parent / "target")],
        capture_output=True,
    )
    if result.returncode:
        raise ValueError(
            "Overlapping unrecognized changes; no production modifications: "
            + result.stdout.decode("utf-8", "replace")[:300]
        )
    return result.stdout

def validate(tree, rel, data):
    """Validate collector and archive guarantees at their actual enforcement points.

    Root collector sends provider HTTP via DailyQuota. Archive HTTP uses
    archive_budget.debit under its own locked ledger; archive quota.py may
    legitimately lack the root-only provider_tier_unverified *reason*.
    Its archive_budget.py MUST independently enforce that very same /status
    and paid-plan authorization, rather than silently relaxing protection.
    """
    src = data.decode("utf-8")
    by_file = {
        ("root", "data_collector/api_football/quota.py"): (
            'paid_priority_floor(state, "live")',
            "priority_floor as paid_priority_floor",
            "provider_header_anomaly",
            "provider_tier_unverified",
            "consumer_daily_budget",
            "quota_header_hold",
        ),
        ("archive", "data_collector/api_football/quota.py"): (
            'paid_priority_floor(state, "live")',
            "priority_floor as paid_priority_floor",
            "quota_header_hold",
            "def charge(self, reserve):",
            "def state(self):",
        ),
        ("root", "data_collector/api_football/paid_quota_policy.py"): (
            "def priority_floor(state, lane):",
            'if lane == "calendar":',
            'if lane == "live":',
        ),
        ("archive", "data_collector/api_football/paid_quota_policy.py"): (
            "def priority_floor(state, lane):",
            'if lane == "calendar":',
            'if lane == "live":',
        ),
        ("root", "data_collector/api_football/live_all_service.py"): (
            "def _adaptive_detail_slots(",
            "for rotation in range(live_detail_slots):",
            "capacity.reserved_heartbeats",
        ),
        ("archive", "provider_data/archive_budget.py"): (
            "CALENDAR_DAILY_BUDGET",
            "PLAYER_DAILY_BUDGET",
            'paid_priority_floor(legacy, "player")',
            'paid_priority_floor(legacy, "calendar")',
            "PROVIDER_TIER_UNVERIFIED",
            "quota_status_baselined_day",
            "confirmed_api_limit",
            "quota_header_hold",
            "paid_quota_active(legacy",
        ),
        ("archive", "provider_data/archive_runner.py"): (
            "CALENDAR_DAILY_BUDGET",
            'quota_mode = "player"',
        ),
        ("root", "scripts/magicscore_match_center_sync.sh"): (
            "SMART LIVE PLAN:",
            "--live-all",
            "api_football_quota_reconcile.py",
        ),
    }
    expected = by_file.get((tree, rel))
    if expected is None:
        raise ValueError(f"Unknown staged file {tree}/{rel}")
    for key in expected:
        if key not in src:
            raise ValueError(f"Missing required {tree} invariant in {rel}: {key}")
    if rel.endswith(".py"):
        ast.parse(src, filename=f"{tree}/{rel}")
    elif rel.endswith(".sh"):
        cmd = subprocess.run(["bash", "-n"], input=data, capture_output=True)
        if cmd.returncode:
            raise ValueError("Invalid shell: " + cmd.stderr.decode()[:300])


def stage(args):
    manifest = []
    args.output.mkdir(parents=True, exist_ok=True)
    for tree, rel in FILES:
        installed = (args.root if tree == "root" else args.archive) / rel
        current = installed.read_bytes()
        old = git(args.worktree, "show", f"{args.base}:{rel}")
        new = git(args.worktree, "show", f"{args.head}:{rel}")
        normalized, policy = normalize(rel, current)
        with tempfile.TemporaryDirectory(dir=args.output) as tmp:
            merged = merge(normalized, old, new, Path(tmp))
        validate(tree, rel, merged)
        staged = args.output / tree / rel
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(merged)
        shutil.copymode(installed, staged)
        manifest.append({
            "tree": tree, "rel": rel,
            "before_sha": hashlib.sha256(current).hexdigest(),
            "after_sha": hashlib.sha256(merged).hexdigest(),
        })
        print(f"STAGED {tree}/{rel} {policy}", flush=True)
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print("STAGED_ALL=PASS files=8")

def verify(args):
    manifest = json.loads((args.output / "manifest.json").read_text())
    if len(manifest) != len(FILES):
        raise ValueError("Partial staging manifest")
    for item in manifest:
        tree, rel = item["tree"], item["rel"]
        installed = (args.root if tree == "root" else args.archive) / rel
        staged = args.output / tree / rel
        if hashlib.sha256(installed.read_bytes()).hexdigest() != item["before_sha"]:
            raise ValueError(f"Installed source changed since preflight: {installed}")
        if hashlib.sha256(staged.read_bytes()).hexdigest() != item["after_sha"]:
            raise ValueError(f"Staged output changed: {staged}")
    print("STAGED_SOURCE_STILL_UNCHANGED=PASS")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=("stage", "verify"))
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--worktree", type=Path)
    p.add_argument("--base")
    p.add_argument("--head")
    args = p.parse_args()
    if args.mode == "stage":
        if not args.worktree or not args.base or not args.head:
            p.error("stage requires worktree, base and head")
        stage(args)
    else:
        verify(args)

if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        print("SAFE MERGE REFUSED:", e, file=sys.stderr)
        raise SystemExit(3)
