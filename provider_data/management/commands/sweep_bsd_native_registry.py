"""Bounded, resumable BSD -> canonical identity sweep; no provider HTTP.

Stages are deliberately sequential: verify tournaments, then clubs, then
matches. Cursor advances only when the complete page succeeded. A finished
pass stays finished until explicitly restarted, avoiding infinite re-scans.
"""
from __future__ import annotations

import fcntl
import json
import os
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from provider_data.services.bsd_tournament_identity_bridge import (
    tournament_candidates, apply_tournament_candidates,
)
from provider_data.services.bsd_team_first_identity import (
    team_first_candidates, apply_team_first,
)
from provider_data.management.commands.reconcile_bsd_native_matches import run_page


STAGES = ("tournament", "team", "match")
VERSION = 1


def fresh():
    return {"version": VERSION, "stage": "tournament",
            "cursors": {name: 0 for name in STAGES}, "complete": False}


def read_state(path):
    if not path.exists():
        return fresh()
    obj = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(obj, dict) or obj.get("version") != VERSION
            or obj.get("stage") not in STAGES
            or type(obj.get("complete")) is not bool
            or not isinstance(obj.get("cursors"), dict)
            or any(type(obj["cursors"].get(key)) is not int
                   or obj["cursors"][key] < 0 for key in STAGES)):
        raise CommandError("Invalid BSD registry cursor state")
    return obj


def save_state(path, state):
    fd, temp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(state, out, sort_keys=True)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def advance(state, count, limit, stage):
    state["cursors"][stage] = count["next_after_id"]
    if count["scanned"] < limit:
        pos = STAGES.index(stage)
        if pos == len(STAGES) - 1:
            state["complete"] = True
        else:
            state["stage"] = STAGES[pos + 1]


def process_page(stage, cursor, limit, apply):
    if stage == "tournament":
        counts, candidates = tournament_candidates(after_id=cursor, limit=limit)
        if apply and candidates:
            counts["apply_result"] = apply_tournament_candidates(candidates)
    elif stage == "team":
        counts, candidates = team_first_candidates(after_id=cursor, limit=limit)
        if apply and candidates:
            counts["apply_result"] = apply_team_first(candidates)
    else:
        counts = run_page(after_id=cursor, limit=limit, apply=False)
        if apply:
            committed = run_page(after_id=cursor, limit=limit, apply=True,
                                 expected_ready=counts.get("ready", 0))
            counts["linked"] = committed.get("linked", 0)
    if counts["scanned"] > limit or counts["next_after_id"] < cursor:
        raise CommandError("Non-monotonic BSD registry page; cursor not saved")
    return counts


class Command(BaseCommand):
    help = "Resumable, offline BSD native identity sweep; dry-run by default"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--state", default="/var/tmp/magicscore_bsd_registry_v1.json")
        parser.add_argument("--pages", type=int, default=1)
        parser.add_argument("--tournament-limit", type=int, default=1000)
        parser.add_argument("--team-limit", type=int, default=2000)
        parser.add_argument("--match-limit", type=int, default=1000)
        parser.add_argument("--new-pass", action="store_true")

    def handle(self, *args, **opts):
        if not 1 <= opts["pages"] <= 20:
            raise CommandError("--pages must be 1..20")
        limits = {"tournament": opts["tournament_limit"],
                  "team": opts["team_limit"], "match": opts["match_limit"]}
        if any(not 1 <= value <= 5000 for value in limits.values()):
            raise CommandError("Page limits must be 1..5000")
        # Preview and APPLY must never share cursor state.
        path = Path(opts["state"] + (".apply" if opts["apply"] else ".preview"))
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = path.with_suffix(path.suffix + ".lock")
        with lock.open("a+") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CommandError("Another registry sweep owns this cursor") from exc
            state = read_state(path)
            if opts["new_pass"]:
                if not state["complete"]:
                    raise CommandError("Cannot start new pass until previous is complete")
                state = fresh()
                save_state(path, state)
            for _ in range(opts["pages"]):
                if state["complete"]:
                    break
                stage = state["stage"]
                cursor = state["cursors"][stage]
                counts = process_page(stage, cursor, limits[stage], opts["apply"])
                advance(state, counts, limits[stage], stage)
                save_state(path, state)
                self.stdout.write(f"BSD REGISTRY {stage.upper()}: " +
                                  " ".join(f"{k}={v}" for k, v in sorted(counts.items())))
            self.stdout.write("BSD REGISTRY CHECKPOINT: " + json.dumps(state, sort_keys=True))
            self.stdout.write("HTTP=0 VPS=UNTOUCHED MODEL_PROMOTIONS=0 MODE=" +
                              ("APPLY" if opts["apply"] else "PREVIEW DB_WRITES=0"))
