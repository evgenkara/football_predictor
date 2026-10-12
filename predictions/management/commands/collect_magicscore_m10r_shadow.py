"""Score only post-freeze rich Candidate Outcome v2 observations."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from predictions.services.model_arena.candidate_scorer_m7 import (
    load_frozen_m7r, predict_m7r,
)
from predictions.services.model_arena.m10r_shadow import (
    RULES, aware_time, load_frozen_m10r, load_prospective_freeze,
    new_rich_candidates, predict_m10r,
)


class Command(BaseCommand):
    help = "Append frozen prospective M10R/M7R scores for new rich Candidate v2 rows."

    def add_arguments(self, parser):
        parser.add_argument("--m10-root", default="artifacts/model_arena/market_residual_m10_v1")
        parser.add_argument("--m7-root", default="artifacts/model_arena/candidate_scorer_m7_v1")
        parser.add_argument("--candidate-root", default="artifacts/model_arena/candidate_outcome_v2")

    def handle(self, *args, **options):
        root = Path(options["m10_root"]).expanduser().resolve()
        m7_root = Path(options["m7_root"]).expanduser().resolve()
        candidate_root = Path(options["candidate_root"]).expanduser().resolve()
        freeze, freeze_hash = load_prospective_freeze(root, candidate_root)
        m10, _ = load_frozen_m10r(root, freeze["manifest"]["sha256"])
        m7, m7_manifest = load_frozen_m7r(m7_root)
        if (m7_manifest["m7r_sha256"] != freeze["m7r_model"]["sha256"]
                or (m7_root / "m7r_model.joblib").resolve()
                != Path(freeze["m7r_model"]["path"]).resolve()):
            raise CommandError("M7R model differs from M10R freeze")
        ledger_path = root / "prospective_shadow.jsonl"
        existing = set()
        if ledger_path.exists():
            with ledger_path.open(encoding="utf-8") as stream:
                for line in stream:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    if row.get("m10_freeze_sha256") != freeze_hash:
                        raise CommandError("M10R ledger freeze hash mismatch")
                    key = (int(row["match_id"]), int(row["outcome"]))
                    if key in existing:
                        raise CommandError(f"Duplicate M10R ledger key: {key}")
                    existing.add(key)
        candidate_path = candidate_root / "candidates.jsonl"
        source_rows = []
        if candidate_path.exists():
            with candidate_path.open(encoding="utf-8") as stream:
                source_rows = [json.loads(line) for line in stream if line.strip()]
        candidates = new_rich_candidates(
            source_rows, existing, aware_time(freeze["frozen_at"]),
            freeze["candidate_outcome_v2"]["freeze_sha256"],
        )
        m10_probs = predict_m10r(m10, candidates)
        m7_probs = predict_m7r(m7, candidates)
        new_rows = []
        for candidate, p10, p7 in zip(candidates, m10_probs, m7_probs):
            odds = float(candidate["odds"])
            ev10, ev7 = float(p10 * odds - 1), float(p7 * odds - 1)
            shadow = dict(
                schema_version=1, experiment=freeze["experiment"],
                m10_freeze_sha256=freeze_hash,
                candidate_freeze_sha256=freeze["candidate_outcome_v2"]["freeze_sha256"],
                candidate_frozen_at=candidate["frozen_at"],
                match_id=int(candidate["match_id"]), kickoff=candidate["kickoff"],
                outcome=int(candidate["outcome"]), outcome_key=candidate["outcome_key"],
                odds=odds, market_probability=float(candidate["market_probability"]),
                rich_avg_probability=float(candidate["rich_avg_probability"]),
                all5_avg_probability=float(candidate["all5_avg_probability"]),
                m7r_probability=float(p7), m10r_probability=float(p10),
                m7r_predicted_ev=ev7, m10r_predicted_ev=ev10,
            )
            shadow.update({name: ev10 >= threshold for name, threshold in RULES.items()})
            new_rows.append(shadow)
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with ledger_path.open("a", encoding="utf-8") as stream:
            for row in new_rows:
                stream.write(json.dumps(row, sort_keys=True, separators=(",", ":")) + "\n")
        self.stdout.write("MAGICSCORE M10R PROSPECTIVE SHADOW COLLECTOR")
        self.stdout.write(f"Freeze: {freeze['frozen_at']} ({freeze_hash})")
        self.stdout.write(f"New rich candidates scored: {len(new_rows)}")
        self.stdout.write(f"Shadow ledger total: {len(existing) + len(new_rows)}")
        for name in RULES:
            self.stdout.write(f"{name}: {sum(row[name] for row in new_rows)} new candidate flags")
        self.stdout.write(f"Ledger: {ledger_path}")
