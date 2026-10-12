"""Frozen prospective M17-v3 Predictability Router v1.

Scientific role:
- MARKET remains the 1X2 probability/prediction engine.
- V091 agreement is a risk signal only.
- No probability correction.
- No outcome replacement.
- No automatic NO_PICK.
- Frozen HIGH / MEDIUM / LOW trust routing.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from django.core.management.base import CommandError
from django.utils import timezone

from predictions.services.model_arena.odds_microstructure_v2 import (
    build_1x2_consensus,
)

EXPERIMENT = "m17_v3_predictability_router_v1"
VERSION = "M17-v3-PREDICTABILITY-v1"

ROOT = Path(
    "artifacts/model_arena/"
    "m17_v3_predictability_router_v1"
)

FREEZE_PATH = ROOT / "prospective_freeze.json"
FREEZE_SHA_PATH = ROOT / "prospective_freeze.sha256"

CANDIDATES_PATH = ROOT / "prospective_candidates.jsonl"
SETTLEMENTS_PATH = ROOT / "prospective_settlements.jsonl"

REPORT_JSON_PATH = ROOT / "prospective_report.json"
REPORT_TXT_PATH = ROOT / "prospective_report.txt"

MODEL_VERSION = "magicscore_1x2_v0.9.1"
PREDICTION_LABEL = "M17_T24"
MARKET_LABEL = "M20_T24"

CHECKPOINTS = (100, 250, 500)

LOW_CONFIDENCE = 0.45
HIGH_CONFIDENCE = 0.60
HIGH_MARGIN = 0.20

OUTCOMES = ("H", "D", "A")
MARKET_KEYS = ("HOME", "DRAW", "AWAY")

RULE_LOW = (
    "market_confidence < 0.45 OR "
    "market_disagrees_with_v091"
)

RULE_HIGH = (
    "market_agrees_with_v091 AND "
    "(market_confidence >= 0.60 OR "
    "market_margin >= 0.20)"
)


def aware(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )

    if value.tzinfo is None:
        raise CommandError("Naive timestamp")

    return value


def sha256_file(path):
    path = Path(path)
    h = hashlib.sha256()

    with path.open("rb") as handle:
        for chunk in iter(
            lambda: handle.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def read_jsonl(path):
    path = Path(path)

    if not path.is_file():
        return []

    rows = []

    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue

            try:
                rows.append(json.loads(line))
            except Exception as exc:
                raise CommandError(
                    f"Bad JSONL {path}:{line_no}: {exc}"
                ) from exc

    return rows


def append_jsonl(path, rows):
    path = Path(path)
    rows = list(rows)

    if not rows:
        return

    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    allow_nan=False,
                    separators=(",", ":"),
                )
                + "\n"
            )

        handle.flush()
        os.fsync(handle.fileno())


def atomic_json(path, value):
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")

    tmp.write_text(
        json.dumps(
            value,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    )

    tmp.replace(path)


def load_freeze():
    if (
        not FREEZE_PATH.is_file()
        or not FREEZE_SHA_PATH.is_file()
    ):
        raise CommandError("M17-v3 freeze missing")

    digest = sha256_file(FREEZE_PATH)
    expected = FREEZE_SHA_PATH.read_text().strip()

    if digest != expected:
        raise CommandError(
            "M17-v3 freeze hash mismatch"
        )

    freeze = json.loads(FREEZE_PATH.read_text())

    if freeze.get("experiment") != EXPERIMENT:
        raise CommandError("Wrong M17-v3 experiment")

    if freeze.get("state") != "FROZEN_PROSPECTIVE_SHADOW":
        raise CommandError("Wrong M17-v3 freeze state")

    if (
        freeze.get("base_probability_engine")
        != "MARKET_1X2"
    ):
        raise CommandError(
            "M17-v3 base engine changed"
        )

    router = freeze.get("router", {})

    if router.get("version") != VERSION:
        raise CommandError(
            "M17-v3 router version changed"
        )

    if (
        router.get("LOW_TRUST", {}).get("rule")
        != RULE_LOW
    ):
        raise CommandError(
            "M17-v3 LOW rule changed"
        )

    if (
        router.get("HIGH_TRUST", {}).get("rule")
        != RULE_HIGH
    ):
        raise CommandError(
            "M17-v3 HIGH rule changed"
        )

    contract = freeze.get(
        "prospective_contract",
        {},
    )

    if contract.get("checkpoints") != list(CHECKPOINTS):
        raise CommandError(
            "M17-v3 checkpoints changed"
        )

    for key in (
        "outcomes_after_freeze_only",
        "no_threshold_tuning",
        "no_feature_tuning",
        "no_reclassification_after_result",
        "append_only_candidate_ledger",
        "append_only_settlement_ledger",
    ):
        if contract.get(key) is not True:
            raise CommandError(
                f"M17-v3 contract changed: {key}"
            )

    # Ensure evidence used to freeze policy was not mutated.
    for item in freeze.get(
        "pinned_inputs",
        {},
    ).values():
        path = Path(item["path"])

        if not path.is_file():
            raise CommandError(
                f"Pinned input missing: {path}"
            )

        if sha256_file(path) != item["sha256"]:
            raise CommandError(
                f"Pinned input changed: {path}"
            )

    return freeze, digest


def route_tier(
    market_confidence,
    market_margin,
    agrees,
):
    """Exact frozen precedence: LOW -> HIGH -> MEDIUM."""

    market_confidence = float(market_confidence)
    market_margin = float(market_margin)
    agrees = bool(agrees)

    if (
        market_confidence < LOW_CONFIDENCE
        or not agrees
    ):
        return "LOW_TRUST"

    if (
        agrees
        and (
            market_confidence >= HIGH_CONFIDENCE
            or market_margin >= HIGH_MARGIN
        )
    ):
        return "HIGH_TRUST"

    return "MEDIUM_TRUST"


def _argmax(values):
    # Same deterministic H/D/A order used by retrospective np.argmax.
    return max(
        range(3),
        key=lambda i: values[i],
    )


def market_features(consensus):
    probabilities = [
        float(consensus["probability"][key])
        for key in MARKET_KEYS
    ]

    if (
        not all(math.isfinite(x) for x in probabilities)
        or abs(sum(probabilities) - 1.0) > 1e-6
    ):
        raise ValueError(
            "Invalid market consensus probabilities"
        )

    idx = _argmax(probabilities)
    ordered = sorted(probabilities, reverse=True)

    return {
        "market_p_home": probabilities[0],
        "market_p_draw": probabilities[1],
        "market_p_away": probabilities[2],
        "market_predicted_outcome": OUTCOMES[idx],
        "market_confidence": probabilities[idx],
        "market_margin": ordered[0] - ordered[1],
    }


def prediction_features(prediction):
    probabilities = [
        float(prediction.p_home),
        float(prediction.p_draw),
        float(prediction.p_away),
    ]

    if not all(
        math.isfinite(x)
        for x in probabilities
    ):
        raise ValueError(
            "Invalid V091 probabilities"
        )

    idx = _argmax(probabilities)

    return {
        "v091_p_home": probabilities[0],
        "v091_p_draw": probabilities[1],
        "v091_p_away": probabilities[2],
        "v091_predicted_outcome": OUTCOMES[idx],
    }


def validate_candidates(rows, freeze_hash):
    seen = set()
    freeze, _ = load_freeze()
    frozen_at = aware(freeze["frozen_at"])

    for row in rows:
        if row.get("experiment") != EXPERIMENT:
            raise CommandError(
                "Wrong candidate experiment"
            )

        if row.get("freeze_sha256") != freeze_hash:
            raise CommandError(
                "Candidate freeze hash mismatch"
            )

        match_id = int(row["match_id"])

        if match_id in seen:
            raise CommandError(
                f"Duplicate candidate match {match_id}"
            )

        seen.add(match_id)

        created = aware(row["candidate_created_at"])
        kickoff = aware(row["kickoff"])
        t24 = aware(row["t24_captured_at"])

        if not (
            frozen_at < created < kickoff
        ):
            raise CommandError(
                f"Candidate chronology invalid {match_id}"
            )

        # Strong prospective boundary: no pre-freeze T24 backfill.
        if not (
            frozen_at < t24 < kickoff
        ):
            raise CommandError(
                f"T24 not prospectively captured {match_id}"
            )

        if (
            aware(row["v091_generated_at"])
            > t24
            or aware(row["v091_data_cutoff"])
            > t24
        ):
            raise CommandError(
                f"V091 not causal at T24 {match_id}"
            )

        expected = route_tier(
            row["market_confidence"],
            row["market_margin"],
            row["market_v091_agree"],
        )

        if row["trust_tier"] != expected:
            raise CommandError(
                f"Trust tier mismatch {match_id}"
            )


def validate_settlements(
    rows,
    candidates,
    freeze_hash,
):
    candidate_map = {
        int(row["match_id"]): row
        for row in candidates
    }

    seen = set()

    for row in rows:
        if row.get("experiment") != EXPERIMENT:
            raise CommandError(
                "Wrong settlement experiment"
            )

        if row.get("freeze_sha256") != freeze_hash:
            raise CommandError(
                "Settlement freeze hash mismatch"
            )

        match_id = int(row["match_id"])

        if match_id not in candidate_map:
            raise CommandError(
                f"Orphan settlement {match_id}"
            )

        if match_id in seen:
            raise CommandError(
                f"Duplicate settlement {match_id}"
            )

        seen.add(match_id)

        if row["settlement_status"] == "FINISHED":
            if row["actual_outcome"] not in OUTCOMES:
                raise CommandError(
                    f"Invalid outcome {match_id}"
                )

            candidate = candidate_map[match_id]

            if (
                bool(row["market_correct"])
                != (
                    candidate[
                        "market_predicted_outcome"
                    ]
                    == row["actual_outcome"]
                )
            ):
                raise CommandError(
                    f"Market settlement mismatch {match_id}"
                )

            if (
                bool(row["v091_correct"])
                != (
                    candidate[
                        "v091_predicted_outcome"
                    ]
                    == row["actual_outcome"]
                )
            ):
                raise CommandError(
                    f"V091 settlement mismatch {match_id}"
                )

        elif row["settlement_status"] != "VOID":
            raise CommandError(
                f"Invalid settlement status {match_id}"
            )


def collect_candidates():
    from predictions.models import (
        ApiFootballOddsSnapshot,
        MagicscorePredictionSnapshot,
    )

    freeze, freeze_hash = load_freeze()
    frozen_at = aware(freeze["frozen_at"])
    now = timezone.now()

    existing = read_jsonl(CANDIDATES_PATH)
    validate_candidates(existing, freeze_hash)

    existing_ids = {
        int(row["match_id"])
        for row in existing
    }

    # Only NEW T24 observations produced after freeze.
    snapshot_rows = list(
        ApiFootballOddsSnapshot.objects
        .filter(
            snapshot_label=MARKET_LABEL,
            available=True,
            captured_at__gt=frozen_at,
            kickoff__gt=now,
        )
        .order_by(
            "match_id",
            "id",
        )
    )

    snapshots = {}

    for snapshot in snapshot_rows:
        match_id = int(snapshot.match_id)

        if match_id in snapshots:
            raise CommandError(
                f"Duplicate M20_T24 snapshot {match_id}"
            )

        snapshots[match_id] = snapshot

    prediction_rows = list(
        MagicscorePredictionSnapshot.objects
        .filter(
            model_version=MODEL_VERSION,
            snapshot_label__iexact=PREDICTION_LABEL,
            match_id__in=list(snapshots),
        )
        .order_by(
            "match_id",
            "generated_at",
            "id",
        )
    )

    predictions = defaultdict(list)

    for prediction in prediction_rows:
        predictions[
            int(prediction.match_id)
        ].append(prediction)

    reasons = Counter()
    output = []

    for match_id, snapshot in sorted(
        snapshots.items(),
        key=lambda item: (
            item[1].kickoff,
            item[0],
        ),
    ):
        if match_id in existing_ids:
            reasons["already_candidate"] += 1
            continue

        if snapshot.kickoff <= now:
            reasons["kickoff_not_future"] += 1
            continue

        if snapshot.captured_at <= frozen_at:
            reasons["t24_before_freeze"] += 1
            continue

        if snapshot.captured_at >= snapshot.kickoff:
            reasons["t24_after_kickoff"] += 1
            continue

        if (
            snapshot.source_updated_at is not None
            and snapshot.source_updated_at
            > snapshot.captured_at
        ):
            reasons["source_after_capture"] += 1
            continue

        eligible_predictions = [
            p
            for p in predictions.get(
                match_id,
                [],
            )
            if (
                p.kickoff == snapshot.kickoff
                and p.generated_at
                <= snapshot.captured_at
                and p.data_cutoff
                <= snapshot.captured_at
            )
        ]

        if not eligible_predictions:
            reasons["missing_v091_asof_t24"] += 1
            continue

        # Latest frozen V091 knowledge available at T24.
        prediction = max(
            eligible_predictions,
            key=lambda p: (
                p.generated_at,
                p.id,
            ),
        )

        consensus = build_1x2_consensus(
            snapshot.raw_data
        )

        if consensus is None:
            reasons["bad_t24_consensus"] += 1
            continue

        try:
            market = market_features(consensus)
            v091 = prediction_features(prediction)
        except ValueError:
            reasons["nonfinite_probability"] += 1
            continue

        agrees = (
            market["market_predicted_outcome"]
            == v091["v091_predicted_outcome"]
        )

        tier = route_tier(
            market["market_confidence"],
            market["market_margin"],
            agrees,
        )

        candidate = {
            "schema_version": 1,
            "experiment": EXPERIMENT,
            "router_version": VERSION,
            "freeze_sha256": freeze_hash,
            "candidate_created_at": now.isoformat(),

            "match_id": match_id,
            "kickoff": snapshot.kickoff.isoformat(),

            "trust_tier": tier,
            "market_v091_agree": agrees,

            **market,
            **v091,

            "v091_snapshot_id": int(
                prediction.id
            ),
            "v091_generated_at":
                prediction.generated_at.isoformat(),
            "v091_data_cutoff":
                prediction.data_cutoff.isoformat(),

            "t24_snapshot_id": int(snapshot.id),
            "t24_captured_at":
                snapshot.captured_at.isoformat(),
            "t24_source_updated_at": (
                snapshot.source_updated_at.isoformat()
                if snapshot.source_updated_at
                is not None
                else None
            ),

            "hours_t24_to_kickoff": (
                (
                    snapshot.kickoff
                    - snapshot.captured_at
                ).total_seconds()
                / 3600.0
            ),

            "bookmaker_count": int(
                consensus["bookmaker_count"]
            ),
            "median_overround": float(
                consensus["median_overround"]
            ),

            "market_median_odds_home": float(
                consensus["median_odds"]["HOME"]
            ),
            "market_median_odds_draw": float(
                consensus["median_odds"]["DRAW"]
            ),
            "market_median_odds_away": float(
                consensus["median_odds"]["AWAY"]
            ),
        }

        output.append(candidate)
        existing_ids.add(match_id)
        reasons["new_candidate"] += 1

    validate_candidates(
        [*existing, *output],
        freeze_hash,
    )

    append_jsonl(
        CANDIDATES_PATH,
        output,
    )

    return {
        "existing": len(existing),
        "new": len(output),
        "total": len(existing) + len(output),
        "reasons": dict(sorted(reasons.items())),
        "tiers_new": dict(
            sorted(
                Counter(
                    row["trust_tier"]
                    for row in output
                ).items()
            )
        ),
    }


def _actual_outcome(match):
    if match.home_score > match.away_score:
        return "H"

    if match.home_score < match.away_score:
        return "A"

    return "D"


def settle_candidates():
    from football.models import Match

    _, freeze_hash = load_freeze()

    candidates = read_jsonl(
        CANDIDATES_PATH
    )
    validate_candidates(
        candidates,
        freeze_hash,
    )

    existing = read_jsonl(
        SETTLEMENTS_PATH
    )
    validate_settlements(
        existing,
        candidates,
        freeze_hash,
    )

    settled_ids = {
        int(row["match_id"])
        for row in existing
    }

    pending_candidates = [
        row
        for row in candidates
        if int(row["match_id"])
        not in settled_ids
    ]

    matches = Match.objects.in_bulk(
        [
            int(row["match_id"])
            for row in pending_candidates
        ]
    )

    now = timezone.now()
    output = []
    reasons = Counter()

    for candidate in pending_candidates:
        match_id = int(candidate["match_id"])
        match = matches.get(match_id)

        if match is None:
            reasons["missing_match"] += 1
            continue

        status = str(match.status).lower()

        if (
            status == "finished"
            and match.home_score is not None
            and match.away_score is not None
        ):
            actual = _actual_outcome(match)

            output.append({
                "schema_version": 1,
                "experiment": EXPERIMENT,
                "freeze_sha256": freeze_hash,

                "match_id": match_id,
                "kickoff": candidate["kickoff"],
                "trust_tier":
                    candidate["trust_tier"],

                "settled_at": now.isoformat(),
                "settlement_status": "FINISHED",

                "actual_outcome": actual,
                "home_score": int(match.home_score),
                "away_score": int(match.away_score),

                "market_correct": (
                    candidate[
                        "market_predicted_outcome"
                    ]
                    == actual
                ),

                "v091_correct": (
                    candidate[
                        "v091_predicted_outcome"
                    ]
                    == actual
                ),
            })

            reasons["finished"] += 1

        elif status == "cancelled":
            output.append({
                "schema_version": 1,
                "experiment": EXPERIMENT,
                "freeze_sha256": freeze_hash,

                "match_id": match_id,
                "kickoff": candidate["kickoff"],
                "trust_tier":
                    candidate["trust_tier"],

                "settled_at": now.isoformat(),
                "settlement_status": "VOID",

                "actual_outcome": None,
                "home_score": None,
                "away_score": None,
                "market_correct": None,
                "v091_correct": None,
            })

            reasons["void_cancelled"] += 1

        else:
            reasons[f"pending_{status}"] += 1

    validate_settlements(
        [*existing, *output],
        candidates,
        freeze_hash,
    )

    append_jsonl(
        SETTLEMENTS_PATH,
        output,
    )

    return {
        "existing": len(existing),
        "new": len(output),
        "total": len(existing) + len(output),
        "reasons": dict(sorted(reasons.items())),
    }


def wilson(hits, n):
    if not n:
        return None

    z = 1.959963984540054
    p = hits / n

    den = 1 + z * z / n

    centre = (
        p + z * z / (2 * n)
    ) / den

    margin = (
        z
        * math.sqrt(
            p * (1 - p) / n
            + z * z / (4 * n * n)
        )
        / den
    )

    return {
        "low": centre - margin,
        "high": centre + margin,
    }


def _accuracy(items):
    n = len(items)

    if not n:
        return {
            "n": 0,
            "accuracy": None,
            "hits": 0,
            "ci95": None,
        }

    hits = sum(
        bool(row["market_correct"])
        for row in items
    )

    return {
        "n": n,
        "hits": hits,
        "accuracy": hits / n,
        "ci95": wilson(hits, n),
    }


def build_report():
    freeze, freeze_hash = load_freeze()

    candidates = read_jsonl(
        CANDIDATES_PATH
    )
    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )

    validate_candidates(
        candidates,
        freeze_hash,
    )
    validate_settlements(
        settlements,
        candidates,
        freeze_hash,
    )

    candidate_map = {
        int(row["match_id"]): row
        for row in candidates
    }

    finished = [
        {
            **candidate_map[int(row["match_id"])],
            **row,
        }
        for row in settlements
        if row["settlement_status"] == "FINISHED"
    ]

    void = [
        row
        for row in settlements
        if row["settlement_status"] == "VOID"
    ]

    tiers = {}

    for tier in (
        "HIGH_TRUST",
        "MEDIUM_TRUST",
        "LOW_TRUST",
    ):
        items = [
            row
            for row in finished
            if row["trust_tier"] == tier
        ]

        metric = _accuracy(items)

        metric["coverage"] = (
            len(items) / len(finished)
            if finished
            else None
        )

        tiers[tier] = metric

    high = tiers["HIGH_TRUST"]
    low = tiers["LOW_TRUST"]

    separation = (
        high["accuracy"] - low["accuracy"]
        if (
            high["accuracy"] is not None
            and low["accuracy"] is not None
        )
        else None
    )

    regimes = {
        "market_confidence_gte_060": _accuracy([
            row for row in finished
            if row["market_confidence"] >= 0.60
        ]),

        "market_margin_gte_020": _accuracy([
            row for row in finished
            if row["market_margin"] >= 0.20
        ]),

        "market_confidence_lt_045": _accuracy([
            row for row in finished
            if row["market_confidence"] < 0.45
        ]),

        "market_v091_disagree": _accuracy([
            row for row in finished
            if not row["market_v091_agree"]
        ]),
    }

    checkpoints = {}

    for point in CHECKPOINTS:
        checkpoints[str(point)] = {
            "target_n": point,
            "settled_valid_n": len(finished),
            "status": (
                "READY"
                if len(finished) >= point
                else "COLLECTING"
            ),
        }

    report = {
        "schema_version": 1,
        "experiment": EXPERIMENT,
        "router_version": VERSION,
        "freeze_sha256": freeze_hash,

        "generated_at":
            timezone.now().isoformat(),

        "policy": {
            "LOW_TRUST": RULE_LOW,
            "HIGH_TRUST": RULE_HIGH,
            "MEDIUM_TRUST":
                "all remaining eligible matches",
            "automatic_no_pick": False,
            "automatic_promotion": False,
            "product_use": False,
        },

        "population": {
            "candidates": len(candidates),
            "settlements": len(settlements),
            "finished": len(finished),
            "void": len(void),
            "unsettled": (
                len(candidates)
                - len(settlements)
            ),
            "candidate_tiers": dict(
                sorted(
                    Counter(
                        row["trust_tier"]
                        for row in candidates
                    ).items()
                )
            ),
        },

        "market_baseline":
            _accuracy(finished),

        "trust_tiers": tiers,

        "high_minus_low_accuracy":
            separation,

        "predeclared_regimes":
            regimes,

        "checkpoints":
            checkpoints,

        "scientific_status": (
            "PROSPECTIVE_ONLY / "
            "NO THRESHOLD TUNING / "
            "NO PRODUCT USE / "
            "NO AUTO PROMOTION"
        ),
    }

    return report


def render_report(report):
    lines = [
        "MAGICSCORE M17-v3 PREDICTABILITY ROUTER SHADOW v1",
        "",
        report["scientific_status"],
        "",
        "POPULATION",
    ]

    for key, value in report["population"].items():
        lines.append(
            f"{key}: {value}"
        )

    lines += [
        "",
        "MARKET BASELINE",
        json.dumps(
            report["market_baseline"],
            sort_keys=True,
        ),
        "",
        "TRUST TIERS",
    ]

    for tier in (
        "HIGH_TRUST",
        "MEDIUM_TRUST",
        "LOW_TRUST",
    ):
        x = report["trust_tiers"][tier]

        acc = (
            f"{x['accuracy']:.4f}"
            if x["accuracy"] is not None
            else "n/a"
        )

        coverage = (
            f"{x['coverage']:.4f}"
            if x["coverage"] is not None
            else "n/a"
        )

        lines.append(
            f"{tier:<13} "
            f"N={x['n']:5} "
            f"ACC={acc} "
            f"COVERAGE={coverage}"
        )

    separation = report[
        "high_minus_low_accuracy"
    ]

    lines += [
        "",
        "HIGH - LOW ACCURACY: "
        + (
            f"{separation:+.4f}"
            if separation is not None
            else "n/a"
        ),
        "",
        "PREDECLARED REGIMES",
    ]

    for name, x in report[
        "predeclared_regimes"
    ].items():
        acc = (
            f"{x['accuracy']:.4f}"
            if x["accuracy"] is not None
            else "n/a"
        )

        lines.append(
            f"{name:<32} "
            f"N={x['n']:5} ACC={acc}"
        )

    lines += [
        "",
        "CHECKPOINTS",
    ]

    for key, value in report[
        "checkpoints"
    ].items():
        lines.append(
            f"N={key}: {value['status']} "
            f"(settled={value['settled_valid_n']})"
        )

    lines.append("")

    return "\n".join(lines)


def write_report():
    report = build_report()

    ROOT.mkdir(
        parents=True,
        exist_ok=True,
    )

    atomic_json(
        REPORT_JSON_PATH,
        report,
    )

    REPORT_TXT_PATH.write_text(
        render_report(report)
    )

    return report
