"""Reconstruct the frozen fit's target IDs without fitting estimators."""

import hashlib
import json
from collections import defaultdict
from itertools import groupby
from pathlib import Path

from predictions.services.magicscore_v091.constants import ROLLING_WINDOW, TRAINING_START_YEAR

from .features import finished_statistics


def _digest(ids):
    return hashlib.sha256("\n".join(map(str, sorted(ids))).encode()).hexdigest()


class _Universe:
    def __init__(self, grouped):
        self.grouped = grouped
        self.history = defaultdict(int)
        self.targets = set()

    def add_group(self, rows):
        if self.grouped:
            for match_id, kickoff, home_id, away_id, _ in rows:
                if (kickoff.year >= TRAINING_START_YEAR and
                        self.history[home_id] >= ROLLING_WINDOW and
                        self.history[away_id] >= ROLLING_WINDOW):
                    self.targets.add(match_id)
            for _, _, home_id, away_id, _ in rows:
                self.history[home_id] += 1
                self.history[away_id] += 1
        else:
            for match_id, kickoff, home_id, away_id, _ in rows:
                if (kickoff.year >= TRAINING_START_YEAR and
                        self.history[home_id] >= ROLLING_WINDOW and
                        self.history[away_id] >= ROLLING_WINDOW):
                    self.targets.add(match_id)
                self.history[home_id] += 1
                self.history[away_id] += 1


def audit_training_universe(cutoff, baseline_manifest, output_json, progress=None):
    """Use the exact canonical stats filter/order and readiness rule of each builder.

    ``created_at < cutoff`` reconstructs the database as available when the
    frozen artifact was fit. The frozen manifest has a count, not target IDs,
    so the reconstruction is explicitly identified as such in the report.
    """
    output = Path(output_json)
    txt = output.with_suffix(".txt")
    if output.exists() or txt.exists():
        raise FileExistsError("Refusing to overwrite training universe audit")
    manifest = json.loads(Path(baseline_manifest).read_text())
    if manifest["fit_cutoff"] != cutoff.isoformat():
        raise ValueError("Audit cutoff differs from frozen baseline fit cutoff")
    universes = {name: _Universe(grouped=name.endswith("grouped")) for name in (
        "current_sequential", "current_grouped", "fit_available_sequential",
        "fit_available_grouped")}
    fields = ("match_id", "match__start_timestamp", "match__home_team_id",
              "match__away_team_id", "created_at")
    rows = finished_statistics(before=cutoff).values_list(*fields).iterator(chunk_size=3000)
    total = late = 0
    late_match_ids = set()
    for _, group in groupby(rows, key=lambda row: row[1]):
        all_rows = list(group)
        fit_rows = [row for row in all_rows if row[4] < cutoff]
        late_match_ids.update(row[0] for row in all_rows if row[4] >= cutoff)
        for name, state in universes.items():
            state.add_group(fit_rows if name.startswith("fit_available") else all_rows)
        total += len(all_rows)
        late += len(all_rows) - len(fit_rows)
        if progress and total // 100000 != (total - len(all_rows)) // 100000:
            progress(f"audited {total:,} historical rows")
    baseline = universes["fit_available_sequential"].targets
    a = universes["current_grouped"].targets
    a_only = a - baseline
    baseline_only = baseline - a
    differences = {
        "intersection": sorted(baseline & a),
        "only_in_v091": sorted(baseline - a),
        "only_in_original_a": sorted(a - baseline),
    }
    report = {
        "cutoff": cutoff.isoformat(),
        "source": "Canonical MatchStatistics rows, ordered by kickoff/match_id/id",
        "frozen_v091_manifest_count": manifest["training_sample_count"],
        "reconstruction_note": "Frozen v0.9.1 manifest stored count but no target IDs; fit-time IDs are reconstructed using MatchStatistics.created_at < fit_cutoff.",
        "history_rows_current": total,
        "history_rows_created_after_fit": late,
        "a_only_targets_created_after_fit": len(a_only & late_match_ids),
        "universes": {name: {"count": len(state.targets), "sha256": _digest(state.targets),
                             **({"target_ids": sorted(state.targets)} if name in (
                                 "fit_available_sequential", "current_grouped") else {})}
                      for name, state in universes.items()},
        "comparison": {name: {"count": len(ids), "sha256": _digest(ids),
                              **({"target_ids": ids} if name != "intersection" else {})}
                       for name, ids in differences.items()},
        "current_order_effect": {
            "sequential_only": sorted(universes["current_sequential"].targets - a),
            "grouped_only": sorted(a - universes["current_sequential"].targets),
        },
        "fit_order_effect": {
            "sequential_only": sorted(baseline - universes["fit_available_grouped"].targets),
            "grouped_only": sorted(universes["fit_available_grouped"].targets - baseline),
        },
        "cause": {
            "late_created_rows": ("The frozen v0.9.1 fit could not see MatchStatistics created after fit_cutoff; "
                                  "the original A scan did not filter those rows. "
                                  f"{len(a_only & late_match_ids)} of {len(a_only)} A-only targets were created after fit_cutoff."),
            "same_kickoff_order": ("v0.9.1 checks readiness, then updates, one row at a time in kickoff/match ID order. "
                                   "Later same-kickoff targets can become ready using an earlier same-kickoff result. "
                                   f"A checks the whole kickoff before any update; {len(baseline_only)} baseline-only targets result."),
            "net_difference": (f"{len(baseline):,} frozen v0.9.1 targets + {len(a_only):,} A-only targets "
                               f"- {len(baseline_only):,} baseline-only targets = {len(a):,} original A targets."),
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, separators=(",", ":"), sort_keys=True) + "\n")
    lines = ["Magicscore training universe audit", f"cutoff={report['cutoff']}",
             f"frozen v0.9.1 manifest count={report['frozen_v091_manifest_count']}",
             f"current history rows={total}; created after fit={late}"]
    for name, entry in report["universes"].items():
        lines.append(f"{name}: {entry['count']} targets sha256={entry['sha256']}")
    for name, entry in report["comparison"].items():
        lines.append(f"{name}: {entry['count']} target IDs: {entry.get('target_ids', 'derived from the two exact sets in JSON') if entry['count'] < 1000 else 'see JSON'}")
    for name in ("current_order_effect", "fit_order_effect"):
        lines.append(f"{name}: {report[name]}")
    lines.extend(report["cause"].values())
    lines.append(report["reconstruction_note"])
    txt.write_text("\n".join(lines) + "\n")
    return report
