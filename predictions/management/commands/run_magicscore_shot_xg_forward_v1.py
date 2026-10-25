"""Freeze shot-xG* forecasts BEFORE kickoff: local, offline, append-only.

Default prints dry-run coverage; --apply pins a model once and appends
unique match predictions. --report scores ONLY previously frozen predictions.
No provider HTTP, no DB writes, no Telegram, no product changes.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from statistics import mean

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from football.models import Match, MatchStatistics
from predictions.models import ApiFootballOddsSnapshot
from predictions.services.model_arena.prospective_v2 import market_from_snapshot
from predictions.services.model_arena import independent_shot_xg_v1 as shot
from predictions.services.model_arena import independent_shot_xg_forward as forward

ROOT = Path("artifacts/model_arena/independent_shot_xg_forward_v1")
FREEZE = ROOT / "model_freeze.json"
LEDGER = ROOT / "prospective_predictions.jsonl"
LOCK = ROOT / ".write.lock"
MAX_STATS = 65000
MAX_FUTURE = 600
FINAL_EXCLUDE = ("finished", "cancelled", "postponed", "abandoned")
STATS_HORIZON_DAYS = 1095


def encoded(row):
    return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def sha256_code():
    h = hashlib.sha256()
    for filename in (shot.__file__, forward.__file__):
        h.update(Path(filename).read_bytes())
    return h.hexdigest()


def verify_model(model):
    if (model.get("experiment") != "independent_shot_xg_forward_v1"
            or model.get("mode") != "prospective_only"
            or model.get("promotion_allowed") is not False
            or model.get("betting_allowed") is not False
            or model.get("model_code_sha256") != sha256_code()):
        raise CommandError("Research model freeze/code mismatch")
    recorded_sha = model.get("model_sha256")
    data = {key: value for key, value in model.items() if key != "model_sha256"}
    computed = hashlib.sha256(encoded(data).encode()).hexdigest()
    if computed != recorded_sha:
        raise CommandError("Research model freeze data was modified")


def get_history(now):
    begin = now-timedelta(days=STATS_HORIZON_DAYS)
    rows = MatchStatistics.objects.filter(
        provider="api_football", match__status="finished",
        match__start_timestamp__gte=begin,
        match__start_timestamp__lte=now-shot.EMBARGO,
        match__home_score__isnull=False,
        match__away_score__isnull=False,
        updated_at__lte=now, match__updated_at__lte=now,
    ).values(
        "match_id", "match__start_timestamp", "updated_at", "match__updated_at",
        "match__home_team_id", "match__away_team_id",
        "match__tournament_id", "match__home_score", "match__away_score",
        *shot.FIELDS,
    ).order_by("-match__start_timestamp", "-match_id")[:MAX_STATS+1]
    result = []
    for r in rows.iterator(chunk_size=1000):
        if len(result) == MAX_STATS:
            break
        item = {
            "id": r["match_id"],
            "kickoff": r["match__start_timestamp"],
            "updated_at": r["updated_at"],
            "result_updated_at": r["match__updated_at"],
            "home_id": r["match__home_team_id"],
            "away_id": r["match__away_team_id"],
            "tournament_id": r["match__tournament_id"],
            "home_goals": r["match__home_score"],
            "away_goals": r["match__away_score"],
        }
        item.update({k: r[k] for k in shot.FIELDS})
        result.append(item)
    return result


def upcoming(now, days):
    rows = Match.objects.filter(
        start_timestamp__gt=now+timedelta(minutes=5),
        start_timestamp__lte=now+timedelta(days=days)
    ).exclude(status__in=FINAL_EXCLUDE).values(
        "id", "start_timestamp", "home_team_id", "away_team_id", "tournament_id"
    ).order_by("start_timestamp", "id")[:MAX_FUTURE]
    return [
        {"id": r["id"], "kickoff": r["start_timestamp"],
         "home_id": r["home_team_id"], "away_id": r["away_team_id"],
         "tournament_id": r["tournament_id"]}
        for r in rows.iterator(chunk_size=500)
    ]


def attach_frozen_market(predictions, now):
    """One historical T24 receipt per fixture, only if already known as-of now."""
    by_id = {p["match_id"]: p for p in predictions}
    matched = 0
    if not by_id:
        return matched
    qs = ApiFootballOddsSnapshot.objects.filter(
        match_id__in=list(by_id), snapshot_label="T24",
        available=True, bookmaker_count__gte=2, captured_at__lte=now
    ).iterator(chunk_size=200)
    for snap in qs:
        candidate = by_id[snap.match_id]
        kickoff = datetime.fromisoformat(candidate["kickoff"])
        if not (snap.kickoff == kickoff and
                snap.source_updated_at is not None and
                snap.source_updated_at <= snap.captured_at and
                snap.captured_at < kickoff and
                snap.captured_at <= now):
            continue
        try:
            payload = market_from_snapshot(snap)
        except (ValueError, TypeError, KeyError, IndexError):
            payload = None
        if payload is None:
            continue
        probs = {side: float(payload["market_p"][index])
                 for index, side in enumerate(("H", "D", "A"))}
        if any(not (0.0 < p < 1.0) for p in probs.values()):
            continue
        candidate["market_1x2"] = probs
        candidate["market_t24_captured_at"] = snap.captured_at.isoformat()
        matched += 1
    return matched


def read_ledger(path):
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as stream:
        return [json.loads(line) for line in stream if line.strip()]


def append(path, rows):
    if not rows:
        return
    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(encoded(row)+"\n")
        stream.flush()
        os.fsync(stream.fileno())


def settle_report(stdout):
    if not FREEZE.is_file():
        raise CommandError("No frozen prospective model; first use --apply.")
    model = json.loads(FREEZE.read_text(encoding="utf-8"))
    verify_model(model)
    records = read_ledger(LEDGER)
    seen = set()
    for r in records:
        mid = int(r["match_id"])
        if mid in seen or r.get("model_sha256") != model["model_sha256"]:
            raise CommandError("corrupted/duplicate frozen prediction ledger")
        seen.add(mid)
        if r.get("betting_allowed") is not False:
            raise CommandError("invalid prospective record")
    matches = Match.objects.filter(
        id__in=seen, status="finished",
        home_score__isnull=False, away_score__isnull=False,
    ).values("id", "updated_at", "home_score", "away_score")
    settled = {r["id"]: r for r in matches.iterator(chunk_size=500)}
    score = defaultdict(list)
    paired = defaultdict(list)
    for r in records:
        match = settled.get(r["match_id"])
        if match is None:
            continue
        decision = datetime.fromisoformat(r["decision_asof"])
        kickoff = __import__("datetime").datetime.fromisoformat(r["kickoff"])
        if not decision < kickoff or match["updated_at"] < kickoff:
            raise CommandError("broken pre-kickoff/result temporal identity")
        for arm in ("shot_proxy", "goals_baseline"):
            metrics = shot.result_metrics(r[arm], match["home_score"], match["away_score"])
            score[arm].append(metrics)
        if "market_1x2" in r:
            for arm in ("shot_proxy", "goals_baseline", "market_1x2"):
                metrics = shot.result_metrics(r[arm], match["home_score"], match["away_score"])
                paired[arm].append(metrics)
    stdout.write(f"PROSPECTIVE_FROZEN={len(records)} SETTLED={len(score['shot_proxy'])} "
                 f"PENDING={len(records)-len(score['shot_proxy'])}")
    for arm in ("shot_proxy", "goals_baseline"):
        vals = score[arm]
        if not vals:
            stdout.write(f"{arm}: N=0")
        else:
            stdout.write(f"{arm}: N={len(vals)} " + " ".join(
                f"{k.upper()}={mean(v[k] for v in vals):.5f}" for k in vals[0]))
    stdout.write(f"MATCHED_T24_SETTLED={len(paired['market_1x2'])}")
    for arm in ("shot_proxy", "goals_baseline", "market_1x2"):
        vals = paired[arm]
        if vals:
            stdout.write(f"MATCHED_{arm}: N={len(vals)} "
                         + " ".join(f"{k.upper()}={mean(v[k] for v in vals):.5f}"
                                    for k in ("rps", "log_loss", "brier")))
    stdout.write("No historical backfill, provider HTTP, DB writes, or promotion.")


class Command(BaseCommand):
    help = "Offline future-only shot-xG* freeze and goal-market predictions"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true",
                            help="Append immutable pre-kickoff shadow forecasts")
        parser.add_argument("--report", action="store_true",
                            help="Read-only score of frozen prospective predictions")
        parser.add_argument("--days", type=int, default=3,
                            help="Forecast horizon (1..7 days), default 3")

    def handle(self, *args, **options):
        if options["apply"] and options["report"]:
            raise CommandError("--apply and --report are mutually exclusive")
        if not 1 <= options["days"] <= 7:
            raise CommandError("--days must be between 1 and 7")
        if options["report"]:
            return settle_report(self.stdout)

        now = timezone.now()
        ROOT.mkdir(parents=True, exist_ok=True) if options["apply"] else None
        if options["apply"]:
            with LOCK.open("a+", encoding="utf-8") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                return self.run(now, options["days"], apply=True)
        return self.run(now, options["days"], apply=False)

    def run(self, now, days, apply):
        if FREEZE.exists():
            model = json.loads(FREEZE.read_text(encoding="utf-8"))
            verify_model(model)
            historical, skipped = forward.training_set(get_history(now), now)
            status = "REUSE_FROZEN_MODEL"
        else:
            model, historical, skipped = forward.trained_model(get_history(now), now)
            if model is None:
                self.stdout.write(f"NO MODEL: usable history={len(historical)} "
                                  f"reasons={skipped}")
                return
            model["model_code_sha256"] = sha256_code()
            model["model_sha256"] = hashlib.sha256(encoded(model).encode()).hexdigest()
            status = "NEW_FORWARD_MODEL"
        targets = upcoming(now, days)
        predictions, no_history = forward.forward_predictions(targets, historical, model, now)
        previous = read_ledger(LEDGER)
        seen = set()
        for record in previous:
            mid = int(record["match_id"])
            if mid in seen or record.get("model_sha256") != model["model_sha256"]:
                raise CommandError("duplicate/drifting existing prospective ledger")
            seen.add(mid)
        predictions = [{**p, "model_sha256": model["model_sha256"]}
                       for p in predictions if p["match_id"] not in seen]
        market_covered = attach_frozen_market(predictions, now)
        self.stdout.write("MAGICSCORE SHOT xG* — HONEST FORWARD MODEL")
        self.stdout.write(f"MODE={status} RESEARCH_ONLY=YES PROVIDER_HTTP=0 DB_WRITES=0")
        self.stdout.write(f"DATA: complete historical stats={len(historical)} "
                          f"invalid={skipped}")
        self.stdout.write(f"UPCOMING={len(targets)} ELIGIBLE_NEW={len(predictions)} "
                          f"MATCHED_T24_FROZEN={market_covered} REASONS={no_history}")
        self.stdout.write(f"FROZEN_PREVIOUS={len(previous)} BETTING_ALLOWED=NO")
        for item in predictions[:5]:
            x = item["shot_proxy"]
            self.stdout.write(
                f"PREMATCH {item['match_id']} {item['kickoff']} "
                f"xG*={x['lambda_home']:.2f}:{x['lambda_away']:.2f} "
                f"1X2={x['H']:.1%}/{x['D']:.1%}/{x['A']:.1%} "
                f"OVER25={x['OU25']:.1%} BTTS={x['BTTS']:.1%}")
        if apply:
            if not predictions and not FREEZE.exists():
                self.stdout.write("NO FREEZE: no eligible future matches; retry on another matchday.")
                return
            if not FREEZE.exists():
                temp = FREEZE.with_suffix(".tmp")
                with temp.open("w", encoding="utf-8") as stream:
                    stream.write(encoded(model)+"\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp, FREEZE)
            append(LEDGER, predictions)
            self.stdout.write(f"FROZEN_NEW={len(predictions)} LEDGER={LEDGER}")
        else:
            self.stdout.write("DRY RUN: no file writes. Use --apply to freeze.")
