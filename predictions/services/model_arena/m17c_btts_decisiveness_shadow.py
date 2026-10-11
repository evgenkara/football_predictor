from __future__ import annotations

import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path


EXPERIMENT = "m17c_btts_model_decisiveness_shadow_v1"

ROOT = Path(
    "artifacts/model_arena/"
    "m17c_btts_model_decisiveness_shadow_v1"
)

FREEZE = "freeze.json"
CANDIDATES = "prospective_candidates.jsonl"
SETTLEMENTS = "prospective_settlements.jsonl"

CHECKPOINTS = (100, 250, 500)

GATES = {
    "primary_auc_min": 0.55,
    "market_support_conditional_auc_min": 0.55,
    "disagreement_conditional_auc_min": 0.55,
    "double_conditional_auc_min": 0.55,
}

HYPOTHESIS_ORIGIN = {
    "source_experiment": "m17b_btts_temporal_fragility_v0",
    "status": "hypothesis_generation_only",
    "secondary_model_gap_fragility_auc": 0.594809,
    "historical_confirmatory_use": False,
}


def utcnow():
    return datetime.now(
        timezone.utc
    )


def iso(value):
    if isinstance(
        value,
        datetime,
    ):
        return value.isoformat()

    return str(value)


def aware(value):
    if isinstance(
        value,
        datetime,
    ):
        result = value
    else:
        result = datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )

    if result.tzinfo is None:
        raise RuntimeError(
            "naive datetime"
        )

    return result


def canonical_bytes(payload):
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def sha256_payload(payload):
    return hashlib.sha256(
        canonical_bytes(
            payload
        )
    ).hexdigest()


def read_json(path):
    return json.loads(
        Path(path).read_text(
            encoding="utf-8"
        )
    )


def write_json_atomic(
    path,
    payload,
):
    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temp = path.with_suffix(
        path.suffix + ".tmp"
    )

    temp.write_text(
        json.dumps(
            payload,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    temp.replace(
        path
    )


def read_jsonl(path):
    path = Path(path)

    if not path.exists():
        return []

    output = []

    for line in path.read_text(
        encoding="utf-8"
    ).splitlines():

        if line.strip():
            output.append(
                json.loads(
                    line
                )
            )

    return output


def append_jsonl(
    path,
    rows,
):
    rows = list(
        rows
    )

    if not rows:
        return

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
        "a",
        encoding="utf-8",
    ) as handle:

        for row in rows:
            handle.write(
                json.dumps(
                    row,
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            handle.write(
                "\n"
            )


def load_freeze(
    root=ROOT,
):
    path = (
        Path(root)
        / FREEZE
    )

    freeze = read_json(
        path
    )

    if freeze.get(
        "experiment"
    ) != EXPERIMENT:
        raise RuntimeError(
            "wrong M17C experiment"
        )

    if tuple(
        freeze.get(
            "checkpoints",
            (),
        )
    ) != CHECKPOINTS:
        raise RuntimeError(
            "wrong M17C checkpoints"
        )

    if freeze.get(
        "gates"
    ) != GATES:
        raise RuntimeError(
            "wrong M17C gates"
        )

    if (
        freeze.get(
            "primary"
        )
        != "1 - abs(P_M13U_YES - P_M13U_NO)"
    ):
        raise RuntimeError(
            "wrong M17C primary"
        )

    digest = sha256_payload(
        freeze
    )

    return (
        freeze,
        digest,
    )


def validate_candidate(
    row,
    freeze,
    digest,
):
    if (
        row.get(
            "experiment"
        )
        != EXPERIMENT
    ):
        raise RuntimeError(
            "wrong candidate experiment"
        )

    if (
        row.get(
            "m17c_freeze_sha256"
        )
        != digest
    ):
        raise RuntimeError(
            "wrong candidate M17C freeze"
        )

    if (
        row.get(
            "m13_freeze_sha256"
        )
        != freeze.get(
            "m13_freeze_sha256"
        )
    ):
        raise RuntimeError(
            "wrong candidate M13U freeze"
        )

    kickoff = aware(
        row[
            "kickoff"
        ]
    )

    created = aware(
        row[
            "candidate_created_at"
        ]
    )

    if created >= kickoff:
        raise RuntimeError(
            "candidate created after kickoff"
        )

    p_yes = float(
        row[
            "m13u_probability_yes"
        ]
    )

    p_no = float(
        row[
            "m13u_probability_no"
        ]
    )

    gap = abs(
        p_yes
        - p_no
    )

    risk = (
        1.0
        - gap
    )

    if abs(
        float(
            row[
                "model_gap"
            ]
        )
        - gap
    ) > 1e-12:
        raise RuntimeError(
            "candidate model_gap mismatch"
        )

    if abs(
        float(
            row[
                "decisiveness_deficit"
            ]
        )
        - risk
    ) > 1e-12:
        raise RuntimeError(
            "candidate risk mismatch"
        )

    expected_side = (
        "YES"
        if p_yes > p_no
        else "NO"
    )

    if p_yes == p_no:
        raise RuntimeError(
            "candidate exact tie"
        )

    if (
        row[
            "selected_side"
        ]
        != expected_side
    ):
        raise RuntimeError(
            "candidate selected side mismatch"
        )


def checked_candidates(
    root=ROOT,
):
    freeze, digest = load_freeze(
        root
    )

    rows = read_jsonl(
        Path(root)
        / CANDIDATES
    )

    seen = set()

    for row in rows:

        validate_candidate(
            row,
            freeze,
            digest,
        )

        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in seen:
            raise RuntimeError(
                f"duplicate M17C match {match_id}"
            )

        seen.add(
            match_id
        )

    return (
        rows,
        freeze,
        digest,
    )



def validate_settlement(
    row,
    candidate,
    freeze,
    digest,
):
    if (
        row.get(
            "experiment"
        )
        != EXPERIMENT
    ):
        raise RuntimeError(
            "wrong settlement experiment"
        )

    if (
        row.get(
            "m17c_freeze_sha256"
        )
        != digest
    ):
        raise RuntimeError(
            "wrong settlement M17C freeze"
        )

    if (
        row.get(
            "m13_freeze_sha256"
        )
        != freeze.get(
            "m13_freeze_sha256"
        )
    ):
        raise RuntimeError(
            "wrong settlement M13U freeze"
        )

    match_id = int(
        row[
            "match_id"
        ]
    )

    if (
        match_id
        != int(
            candidate[
                "match_id"
            ]
        )
    ):
        raise RuntimeError(
            "settlement candidate match mismatch"
        )

    selected_side = str(
        row[
            "selected_side"
        ]
    )

    if (
        selected_side
        != candidate[
            "selected_side"
        ]
    ):
        raise RuntimeError(
            f"settlement selected side mismatch {match_id}"
        )

    home_goals = row[
        "home_goals"
    ]

    away_goals = row[
        "away_goals"
    ]

    if (
        type(
            home_goals
        )
        is not int
        or home_goals < 0
    ):
        raise RuntimeError(
            f"invalid settlement home_goals {match_id}"
        )

    if (
        type(
            away_goals
        )
        is not int
        or away_goals < 0
    ):
        raise RuntimeError(
            f"invalid settlement away_goals {match_id}"
        )

    hit = row[
        "hit"
    ]

    if type(
        hit
    ) is not bool:
        raise RuntimeError(
            f"invalid settlement hit type {match_id}"
        )

    actual_side = (
        "YES"
        if (
            home_goals > 0
            and away_goals > 0
        )
        else "NO"
    )

    expected_hit = (
        selected_side
        == actual_side
    )

    if hit != expected_hit:
        raise RuntimeError(
            f"settlement score/hit mismatch {match_id}"
        )

    settled_at = aware(
        row[
            "settled_at"
        ]
    )

    kickoff = aware(
        candidate[
            "kickoff"
        ]
    )

    if settled_at < kickoff:
        raise RuntimeError(
            f"settlement before kickoff {match_id}"
        )


def checked_settlements(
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

def auc_binary(
    positive_scores,
    negative_scores,
):
    positive = [
        float(value)
        for value in positive_scores
        if math.isfinite(
            float(value)
        )
    ]

    negative = [
        float(value)
        for value in negative_scores
        if math.isfinite(
            float(value)
        )
    ]

    if (
        not positive
        or not negative
    ):
        return None

    items = [
        (value, 1)
        for value in positive
    ] + [
        (value, 0)
        for value in negative
    ]

    items.sort(
        key=lambda item:
            item[0]
    )

    rank_sum = 0.0
    index = 0

    while index < len(
        items
    ):
        end = index + 1

        while (
            end < len(items)
            and items[end][0]
            == items[index][0]
        ):
            end += 1

        average_rank = (
            (index + 1)
            + end
        ) / 2.0

        positives = sum(
            label
            for _, label
            in items[index:end]
        )

        rank_sum += (
            average_rank
            * positives
        )

        index = end

    n_positive = len(
        positive
    )

    n_negative = len(
        negative
    )

    return (
        rank_sum
        - n_positive
        * (n_positive + 1)
        / 2.0
    ) / (
        n_positive
        * n_negative
    )


def rank_groups(
    rows,
    key,
    groups=5,
):
    ordered = sorted(
        rows,
        key=lambda row: (
            float(
                row[key]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    result = {}

    for index, row in enumerate(
        ordered
    ):
        bucket = min(
            groups - 1,
            index
            * groups
            // len(ordered),
        )

        result[
            int(
                row[
                    "match_id"
                ]
            )
        ] = (
            bucket + 1
        )

    return result


def pair_weighted_auc(
    rows,
    score_key,
    group_key,
):
    numerator = 0.0
    denominator = 0

    for group in sorted({
        row[
            group_key
        ]
        for row
        in rows
    }):

        subset = [
            row
            for row
            in rows
            if row[
                group_key
            ] == group
        ]

        loss = [
            row[
                score_key
            ]
            for row in subset
            if not row[
                "hit"
            ]
        ]

        correct = [
            row[
                score_key
            ]
            for row in subset
            if row[
                "hit"
            ]
        ]

        auc = auc_binary(
            loss,
            correct,
        )

        pairs = (
            len(loss)
            * len(correct)
        )

        if (
            auc is not None
            and pairs > 0
        ):
            numerator += (
                auc
                * pairs
            )

            denominator += (
                pairs
            )

    if denominator == 0:
        return None

    return (
        numerator
        / denominator
    )


def evaluate_rows(
    rows,
):
    rows = list(
        rows
    )

    if not rows:
        return {
            "n": 0,
            "accuracy": None,
            "primary_auc": None,
            "market_support_conditional_auc": None,
            "disagreement_conditional_auc": None,
            "double_conditional_auc": None,
        }

    primary_auc = auc_binary(
        [
            row[
                "decisiveness_deficit"
            ]
            for row in rows
            if not row[
                "hit"
            ]
        ],
        [
            row[
                "decisiveness_deficit"
            ]
            for row in rows
            if row[
                "hit"
            ]
        ],
    )

    market_groups = rank_groups(
        rows,
        "selected_market_probability",
    )

    disagreement_groups = rank_groups(
        rows,
        "abs_model_market_disagreement",
    )

    work = []

    for row in rows:
        item = dict(
            row
        )

        match_id = int(
            row[
                "match_id"
            ]
        )

        item[
            "_market_q"
        ] = market_groups[
            match_id
        ]

        item[
            "_disagreement_q"
        ] = disagreement_groups[
            match_id
        ]

        item[
            "_double"
        ] = (
            f"M"
            f"{item['_market_q']}"
            f"D"
            f"{item['_disagreement_q']}"
        )

        work.append(
            item
        )

    market_auc = pair_weighted_auc(
        work,
        "decisiveness_deficit",
        "_market_q",
    )

    disagreement_auc = pair_weighted_auc(
        work,
        "decisiveness_deficit",
        "_disagreement_q",
    )

    double_auc = pair_weighted_auc(
        work,
        "decisiveness_deficit",
        "_double",
    )

    return {
        "n": len(
            rows
        ),

        "accuracy": (
            sum(
                bool(
                    row[
                        "hit"
                    ]
                )
                for row
                in rows
            )
            / len(
                rows
            )
        ),

        "primary_auc": (
            primary_auc
        ),

        "market_support_conditional_auc": (
            market_auc
        ),

        "disagreement_conditional_auc": (
            disagreement_auc
        ),

        "double_conditional_auc": (
            double_auc
        ),
    }


def checkpoint_prefix(
    candidates,
    settlements,
    checkpoint,
):
    ordered = sorted(
        candidates,
        key=lambda row: (
            aware(
                row[
                    "candidate_created_at"
                ]
            ),
            aware(
                row[
                    "kickoff"
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
        ),
    )

    if len(
        ordered
    ) < checkpoint:
        return (
            "INSUFFICIENT_CANDIDATES",
            [],
        )

    prefix = ordered[
        :checkpoint
    ]

    settlements_by_match = {}

    for row in settlements:
        match_id = int(
            row[
                "match_id"
            ]
        )

        if match_id in settlements_by_match:
            raise RuntimeError(
                f"duplicate M17C settlement {match_id}"
            )

        settlements_by_match[
            match_id
        ] = row

    joined = []

    for candidate in prefix:
        match_id = int(
            candidate[
                "match_id"
            ]
        )

        settlement = (
            settlements_by_match.get(
                match_id
            )
        )

        if settlement is None:
            return (
                "PENDING_SETTLEMENTS",
                joined,
            )

        joined.append({
            **candidate,
            "hit": bool(
                settlement[
                    "hit"
                ]
            ),
        })

    return (
        "READY",
        joined,
    )
