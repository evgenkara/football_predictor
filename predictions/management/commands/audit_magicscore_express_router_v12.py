"""Read-only source compatibility preflight before freezing Express OPEN v1.2."""
from collections import Counter, deque
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from predictions.services.model_arena import express_router_v12 as m


class Command(BaseCommand):
    help = "Read-only integrity/schema preflight of Pairwise v2 and matrix for Express OPEN v1.2"

    def handle(self, *args, **kwargs):
        try:
            m.verify_parents()
            if not m.V11_FREEZE.is_file():
                raise ValueError("v1.1 control freeze missing")
            if not m.PARENT_CANDIDATES.is_file():
                raise ValueError("parent prospective candidates missing")
            if not m.MATRIX.is_file():
                raise ValueError("candidate matrix missing")
            if not m.PARENT_SETTLEMENTS.is_file():
                raise ValueError("parent settlement journal missing")

            candidate_count = 0
            markets = Counter()
            recent = deque(maxlen=60)
            with m.PARENT_CANDIDATES.open(encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    candidate_count += 1
                    markets[row.get("selected_market")] += 1
                    recent.append(row)
            for row in recent:
                required = ("match_id", "kickoff", "decision_asof", "goal_state_asof",
                            "selected_market", "selected_outcome", "freeze_sha256")
                if any(row.get(field) is None for field in required):
                    raise ValueError("parent recent candidate schema incomplete")
                if row["freeze_sha256"] != m.PARENT_SHA:
                    raise ValueError("parent candidate frozen checksum mismatch")
                m.parse_dt(row["kickoff"])
                m.parse_dt(row["decision_asof"])
                m.parse_dt(row["goal_state_asof"])

            settlement_count = 0
            missing_times = 0
            missing_results = 0
            with m.PARENT_SETTLEMENTS.open(encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    row = json.loads(line)
                    settlement_count += 1
                    if row.get("settled_at") is None:
                        missing_times += 1
                    else:
                        m.parse_dt(row["settled_at"])
                    if row.get("settlement_type") == "FINISHED" and row.get("hit_selected") is None:
                        missing_results += 1
            if missing_times or missing_results:
                raise ValueError(
                    f"parent settlement schema incomplete: missing settled_at={missing_times}, "
                    f"missing hit_selected={missing_results}; freeze blocked"
                )
            self.stdout.write("EXPRESS v1.2 SOURCE PREFLIGHT OK — READ ONLY")
            self.stdout.write(f"pairwise_candidates: {candidate_count}")
            self.stdout.write(f"markets: {dict(markets)}")
            self.stdout.write(f"parent_settlements: {settlement_count}")
            self.stdout.write(f"matrix_exists: {m.MATRIX.is_file()}")
            self.stdout.write("Double Chance: excluded (no frozen Pairwise v2 source)")
            self.stdout.write("VALUE: disabled (no verified calibrated model edge)")
            self.stdout.write("No files modified.")
        except Exception as exc:
            raise CommandError(str(exc)) from exc
