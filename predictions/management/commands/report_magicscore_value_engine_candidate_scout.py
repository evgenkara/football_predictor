"""All-model 1X2 value scout on immutable Candidate Outcome v2 ledgers.

Does not start collectors, touch DB, consume quotas, or publish picks.
"""
from collections import Counter, defaultdict
from math import log
from pathlib import Path
from random import Random
from statistics import mean

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.candidate_outcomes_v2 import load_freeze
from predictions.services.model_arena.value_engine_candidate_scout import (
    EXPERTS, prepare, replay, summarize, logloss,
)
from predictions.services.model_arena.value_engine_v3 import number
from predictions.services.model_arena.value_engine_v3 import parse_time
from predictions.services.model_arena.value_engine_candidate_scout import TZ
import json

ROOT = Path("artifacts/model_arena/candidate_outcome_v2")


def read_jsonl(path):
    if not path.is_file():
        raise CommandError(f"Frozen prospective ledger missing: {path}")
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class Command(BaseCommand):
    help = "Read-only prequential comparison of all frozen 1X2 outcome experts"

    def handle(self, *args, **options):
        _, digest = load_freeze(ROOT)
        candidates = read_jsonl(ROOT / "candidates.jsonl")
        settlements = read_jsonl(ROOT / "settlements.jsonl")
        tickets, results, skipped = prepare(candidates, settlements, freeze_hash=digest)
        stats = Counter()
        choices, evaluated = replay(tickets, results, counters=stats)
        totals = summarize(tickets, choices, evaluated)
        self.stdout.write("MAGICSCORE VALUE ENGINE — FROZEN 1X2 CANDIDATE SCOUT")
        self.stdout.write(f"Source: {ROOT} SHA={digest} | HTTP=0 DB_READ=0 DB_WRITE=0")
        self.stdout.write(f"Raw candidates={len(candidates)} tickets={totals['tickets']} "
                          f"matches={totals['matches']} settled_tickets={len(results)}")
        self.stdout.write(f"Excluded={skipped} Decision_gates={dict(stats)}")
        self.stdout.write("EXPERT QUALITY: Bernoulli log loss on each expert's identical ticket universe")
        for expert in EXPERTS:
            all_rows = [(r, results[(r['match_id'], r['outcome'])])
                        for r in tickets
                        if expert in r["models"] and (r["match_id"], r["outcome"]) in results]
            if not all_rows:
                self.stdout.write(f"{expert}: N=0")
                continue
            baseline = mean(logloss(r["market"], x["hit"]) for r, x in all_rows)
            model = mean(logloss(r["models"][expert], x["hit"]) for r, x in all_rows)
            bs_market = mean((r["market"]-int(x["hit"]))**2 for r, x in all_rows)
            bs_model = mean((r["models"][expert]-int(x["hit"]))**2 for r, x in all_rows)
            self.stdout.write(f"{expert}: N={len(all_rows)} "
                              f"MARKET_LL={baseline:.5f} MODEL_LL={model:.5f} "
                              f"MARKET_BRIER={bs_market:.5f} MODEL_BRIER={bs_model:.5f}")
        picks = [x for x in choices if x]
        pending = len(picks)-len(evaluated)
        total = totals["settled"]
        roi = f"{totals['roi']:+.2%}" if totals["roi"] is not None else "N/A"
        self.stdout.write(
            f"DECISIONS={totals['decisions']} NO_PICK={totals['no_pick']} "
            f"SINGLES={totals['selected']} SETTLED={total} PENDING={pending} "
            f"P/L={totals['profit']:+.2f}u ROI={roi}")
        expert_counts = defaultdict(int)
        for pick in picks:
            expert_counts[pick["expert"]] += 1
        self.stdout.write(f"SELECTED_EXPERTS={dict(sorted(expert_counts.items()))}")
        day_profits = defaultdict(list)
        for pick, result in evaluated:
            day_profits[pick["day"]].append(pick["odds"]-1 if result["hit"] else -1)
        if len(day_profits) >= 8:
            blocks = [(sum(v), len(v)) for _, v in sorted(day_profits.items())]
            rng = Random(20261025)
            samples = []
            for _ in range(1000):
                drawn = rng.choices(blocks, k=len(blocks))
                samples.append(sum(p for p, _ in drawn)/sum(n for _, n in drawn))
            samples.sort()
            self.stdout.write(f"ROI_DAY_BOOTSTRAP_95=[{samples[24]:+.2%}, {samples[974]:+.2%}] "
                              f"SETTLED_DAYS={len(day_profits)}")
        else:
            self.stdout.write(f"ROI_DAY_BOOTSTRAP_95=N/A SETTLED_DAYS={len(day_profits)} "
                              "(at least 8 required)")
        self.stdout.write(
            "RESEARCH-ONLY: reference T24 odds are not executable; "
            "no M10R/M7R scoring_asof, no express bets, no model promotion.")
