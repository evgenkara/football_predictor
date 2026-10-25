"""One-command evaluation or prospective freeze of Value Engine v3.

Default --replay: read only; --collect: persist pre-kickoff shadow decisions.
Neither mode sends messages, touches DB, or requests provider data.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
from collections import Counter, defaultdict
from math import log
from random import Random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena import value_engine_v3 as engine
from predictions.services.model_arena.candidate_matrix_v2 import (
    FEATURE_PATH, TARGET_PATH,
)

ROOT = Path("artifacts/model_arena/value_engine_v3")
FREEZE = ROOT / "freeze.json"
DECISIONS = ROOT / "prospective_decisions.jsonl"
PAIRS = ROOT / "prospective_pairs.jsonl"
LOCK = ROOT / ".collect.lock"
EXPERIMENT = "value_engine_v3_causal_v1"


def json_rows(path):
    if not path.is_file():
        return None
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def digest():
    return hashlib.sha256(Path(engine.__file__).read_bytes()).hexdigest()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=lambda x: x.isoformat() if isinstance(x, datetime)
                      else (_ for _ in ()).throw(TypeError(type(x).__name__)))


def append(path, items):
    if not items:
        return
    with open(path, "a", encoding="utf-8") as out:
        for item in items:
            out.write(dumps(item)+"\n")
        out.flush()
        os.fsync(out.fileno())


def confidence_interval(paid):
    """Descriptive day-block bootstrap, not proof of future profitability."""
    groups = defaultdict(list)
    for day, profit in paid:
        groups[day].append(profit)
    if len(groups) < 8:
        return "N/A (<8 settled days)"
    blocks = [(sum(v), len(v)) for _, v in sorted(groups.items())]
    rng = Random(20261025)
    samples = []
    for _ in range(1000):
        sample = rng.choices(blocks, k=len(blocks))
        samples.append(sum(p for p, _ in sample)/sum(n for _, n in sample))
    samples.sort()
    return f"[{samples[24]:+.2%}, {samples[974]:+.2%}]"


def market_quality(features, labels, stdout):
    """Proper scores on all settled and causally available features, not picks."""
    by_market = defaultdict(list)
    for raw in features:
        row = engine.extract(raw)
        if row is None or row["match_id"] not in labels:
            continue
        for market, state in row["markets"].items():
            label = labels[row["match_id"]].get(market)
            if label not in engine.MARKETS[market]:
                continue
            fair = state["fair"]
            model = state["model"]
            y = {side: 1.0 if side == label else 0.0
                 for side in engine.MARKETS[market]}
            for name, probs in sorted(state.get("variants", {}).items()):
                by_market[market].append((
                    name, -log(fair[label]), -log(probs[label]),
                    sum((fair[side]-y[side])**2 for side in y),
                    sum((probs[side]-y[side])**2 for side in y)))
    for market in engine.MARKETS:
        values = by_market[market]
        if not values:
            stdout.write(f"{market} QUALITY N=0 (no causal quotes or model state)")
            continue
        for name in sorted({row[0] for row in values}):
            arm = [row for row in values if row[0] == name]
            av = [sum(row[i] for row in arm)/len(arm) for i in range(1, 5)]
            stdout.write(f"{market}/{name} QUALITY N={len(arm)} "
                         f"MARKET_LL={av[0]:.5f} MODEL_LL={av[1]:.5f} "
                         f"MARKET_BRIER={av[2]:.5f} MODEL_BRIER={av[3]:.5f}")


def print_report(stdout, items, labels, pairs):
    selected = [v for v in items if v["status"] == "SINGLE"]
    finished = [x for x in selected if x["match_id"] in labels]
    stdout.write(f"DECISIONS={len(items)} NO_PICK={len(items)-len(selected)} SINGLES={len(selected)}")
    for market in engine.MARKETS:
        arm = [p for p in finished if p["market"] == market]
        profits = [(p["odds"]-1) if labels[p["match_id"]][market] == p["side"] else -1
                   for p in arm]
        roi = sum(profits)/len(profits) if profits else None
        stdout.write(f"{market}: N={len(arm)} PROFIT={sum(profits):+.3f}u "
                     f"ROI={roi:+.2%}" if roi is not None else f"{market}: N=0 ROI=N/A")
    settled_pairs = []
    for p in pairs:
        legs = p["legs"]
        if any(leg["match_id"] not in labels for leg in legs):
            continue
        won = all(labels[leg["match_id"]][leg["market"]] == leg["side"]
                  for leg in legs)
        settled_pairs.append(p["odds"]-1 if won else -1)
    roi = sum(settled_pairs)/len(settled_pairs) if settled_pairs else None
    stdout.write(f"PAIRS_TOTAL={len(pairs)} SETTLED={len(settled_pairs)} "
                 f"ROI={roi:+.2%}" if roi is not None
                 else f"PAIRS_TOTAL={len(pairs)} SETTLED=0 ROI=N/A")
    # Distinct portfolio: paired legs are *replaced*, never counted again
    # as singles. We must not conflate arm research with money at risk.
    paired_ids = [int(mid) for p in pairs for mid in p["match_ids"]]
    if len(paired_ids) != len(set(paired_ids)):
        raise CommandError("pair portfolio reuses fixture")
    independent = [p for p in finished if p["match_id"] not in paired_ids]
    single_paid = [(p["day"], (p["odds"]-1 if
                    labels[p["match_id"]][p["market"]] == p["side"] else -1))
                   for p in independent]
    pair_paid = [(p["day"], (p["odds"]-1 if all(
                    labels[leg["match_id"]][leg["market"]] == leg["side"]
                    for leg in p["legs"]) else -1))
                 for p in pairs
                 if all(leg["match_id"] in labels for leg in p["legs"])]
    paid = single_paid + pair_paid
    profits = [profit for _, profit in paid]
    roi = sum(profits)/len(profits) if profits else None
    stdout.write(f"DISJOINT_PORTFOLIO SETTLED={len(profits)} "
                 f"P/L={sum(profits):+.3f}u ROI={roi:+.2%} "
                 f"CI95_DAY={confidence_interval(paid)}"
                 if roi is not None else "DISJOINT_PORTFOLIO SETTLED=0 ROI=N/A")


def collect(features, targets, now, stdout):
    """Only decisions observed AFTER the first freeze, BEFORE kickoff, append-only."""
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        actual = digest()
        if FREEZE.exists():
            freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
            if (freeze.get("experiment") != EXPERIMENT
                    or freeze.get("engine_sha256") != actual
                    or freeze.get("product_use") is not False):
                raise CommandError("Value Engine v3 freeze/code mismatch: no auto-migration")
        else:
            freeze = {"experiment": EXPERIMENT, "engine_sha256": actual,
                      "frozen_at": now.isoformat(),
                      "product_use": False, "automatic_promotion": False}
            tmp = FREEZE.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(dumps(freeze)+"\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, FREEZE)
        frozen_at = engine.parse_time(freeze["frozen_at"])
        previous = json_rows(DECISIONS) or []
        previous_pairs = json_rows(PAIRS) or []
        seen = {int(r["match_id"]) for r in previous}
        if len(seen) != len(previous):
            raise CommandError("duplicate prospective match decision")
        active = []
        for raw in features:
            row = engine.extract(raw)
            if row is None:
                continue
            if (row["match_id"] in seen or row["decision"] <= frozen_at
                    or row["decision"] > now or row["kickoff"] <= now
                    or now-row["decision"] > timedelta(minutes=15)):
                continue
            # The decision uses live-available reference quotes, never a
            # matrix quote already old by the time this job actually runs.
            row["markets"] = {
                market: state for market, state in row["markets"].items()
                if all(now-q["captured"] <= timedelta(minutes=15)
                       for q in state["quotes"].values())
            }
            active.append(row)
        ids = [r["match_id"] for r in active]
        if len(ids) != len(set(ids)):
            raise CommandError("duplicate current candidate match")
        # Label source is physically separate. Historical results are never
        # fetched for active matches, and always lag the decision by >=72h.
        lookup = {}
        feature_map = {}
        for raw in features:
            row = engine.extract(raw)
            if row is not None:
                feature_map[row["match_id"]] = row
        for t in targets:
            mid = int(t["match_id"])
            if mid in lookup:
                raise CommandError("duplicate historic target")
            if all(t.get(engine.LABELS[m]) in engine.MARKETS[m] for m in engine.MARKETS):
                lookup[mid] = {m: t[engine.LABELS[m]] for m in engine.MARKETS}
        decisions = []
        calibration_day = None
        fitted = {}
        for row in sorted(active, key=lambda r: (r["decision"], r["match_id"])):
            day = row["decision"].date()
            if day != calibration_day:
                history = [(old, lookup[mid]) for mid, old in feature_map.items()
                           if mid in lookup and old["kickoff"]+engine.EMBARGO <= row["decision"]]
                fitted = {m: engine.fit_evidence(history, m) for m in engine.MARKETS}
                calibration_day = day
            decisions.append(engine.choose(row, fitted))
        for d in decisions:
            d.update({"freeze_engine_sha256": actual, "experiment": EXPERIMENT,
                      "observed_at": now})
        # Prospective pair tickets are chosen NOW, not reconstructed on settle.
        pairs = engine.build_pairs(decisions, built_at=now)
        already_used = {int(mid) for p in previous_pairs for mid in p["match_ids"]}
        pairs = [p for p in pairs if not (set(p["match_ids"]) & already_used)]
        for p in pairs:
            p.update({"freeze_engine_sha256": actual, "experiment": EXPERIMENT,
                      "built_at": now})
        append(DECISIONS, decisions)
        append(PAIRS, pairs)
        stdout.write(f"FROZEN={freeze['frozen_at']} NEW={len(decisions)} "
                     f"NO_PICK={sum(d['status']=='NO_PICK' for d in decisions)} "
                     f"SINGLES={sum(d['status']=='SINGLE' for d in decisions)} "
                     f"NEW_PAIRS={len(pairs)} HTTP=0 PRODUCT_USE=0")


class Command(BaseCommand):
    help = "Read-only walk-forward evaluation or prospective shadow collect, no providers"

    def add_arguments(self, parser):
        parser.add_argument("--collect", action="store_true",
                            help="Start/continue immutable pre-kickoff shadow ledger")
        parser.add_argument("--prospective-report", action="store_true",
                            help="Read already frozen prospective decisions and settle in memory")

    def handle(self, *args, **options):
        if options["collect"] and options["prospective_report"]:
            raise CommandError("choose --collect OR --prospective-report")
        features, targets = json_rows(FEATURE_PATH), json_rows(TARGET_PATH)
        if features is None or targets is None:
            raise CommandError(
                "Candidate Matrix v2 feature and target files required; "
                "run build_magicscore_candidate_matrix_v2 offline first")
        if options["collect"]:
            return collect(features, targets, datetime.now(timezone.utc), self.stdout)
        labels = {}
        for t in targets:
            mid = int(t["match_id"])
            if mid in labels:
                raise CommandError("duplicate target")
            if all(t.get(engine.LABELS[m]) in engine.MARKETS[m] for m in engine.MARKETS):
                labels[mid] = {m: t[engine.LABELS[m]] for m in engine.MARKETS}
        if options["prospective_report"]:
            decisions = json_rows(DECISIONS) or []
            pairs = json_rows(PAIRS) or []
            for d in decisions:
                d["match_id"] = int(d["match_id"])
            self.stdout.write("PROSPECTIVE FROZEN LEDGER — odds are NOT executable quotes")
            print_report(self.stdout, decisions, labels, pairs)
        else:
            self.stdout.write("PREQUENTIAL REPLAY: historical simulation, not live proof")
            decisions, labels = engine.chronological(features, targets)
            market_quality(features, labels, self.stdout)
            print_report(self.stdout, decisions, labels, engine.build_pairs(decisions))
            self.stdout.write("NO PICK does not imply a failed model; no publication authorized.")
        self.stdout.write("No provider HTTP, DB writes, Telegram calls or production promotion.")
