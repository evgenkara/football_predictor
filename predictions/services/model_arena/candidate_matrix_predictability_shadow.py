from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from football.models import Match


EXPERIMENT = "candidate_matrix_predictability_router_v1"

ROOT = Path(
    "artifacts/model_arena/"
    "candidate_matrix_predictability_router_v1"
)
FREEZE = ROOT / "prospective_freeze.json"
FREEZE_SHA = ROOT / "prospective_freeze.sha256"
CANDIDATES = ROOT / "prospective_candidates.jsonl"
SETTLEMENTS = ROOT / "prospective_settlements.jsonl"
REPORT_JSON = ROOT / "prospective_report.json"
REPORT_TXT = ROOT / "prospective_report.txt"
LOCK = ROOT / ".prospective.lock"

MATRIX = Path(
    "artifacts/model_arena/candidate_matrix_v1/"
    "candidate_matrix.jsonl.gz"
)


def utcnow():
    return datetime.now(timezone.utc)


def parse_dt(value):
    return datetime.fromisoformat(
        str(value).replace("Z", "+00:00")
    )


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(
            lambda: fh.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)
    return h.hexdigest()


@contextmanager
def locked():
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def read_jsonl(path):
    if not path.exists():
        return []

    opener = (
        gzip.open
        if path.suffix == ".gz"
        else open
    )

    with opener(
        path,
        "rt",
        encoding="utf-8",
    ) as fh:
        return [
            json.loads(line)
            for line in fh
            if line.strip()
        ]


def append_jsonl(path, row):
    with open(
        path,
        "a",
        encoding="utf-8",
    ) as fh:
        fh.write(
            json.dumps(
                row,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )
        fh.flush()


def load_freeze():
    if not FREEZE.exists():
        raise RuntimeError(
            "Predictability freeze missing"
        )

    if not FREEZE_SHA.exists():
        raise RuntimeError(
            "Predictability freeze SHA missing"
        )

    expected = (
        FREEZE_SHA
        .read_text(encoding="utf-8")
        .strip()
    )
    actual = sha256(FREEZE)

    if expected != actual:
        raise RuntimeError(
            "Predictability freeze hash mismatch"
        )

    freeze = json.loads(
        FREEZE.read_text(encoding="utf-8")
    )

    if freeze.get("experiment") != EXPERIMENT:
        raise RuntimeError(
            "Unexpected freeze experiment"
        )

    contract = freeze.get(
        "prospective_contract",
        {},
    )

    required = {
        "future_rows_only": True,
        "no_threshold_tuning": True,
        "no_reclassification_after_result": True,
        "product_use": False,
        "automatic_promotion": False,
        "append_only": True,
    }

    for key, value in required.items():
        if contract.get(key) != value:
            raise RuntimeError(
                f"Freeze contract mismatch: {key}"
            )

    return freeze, actual


def classify_ou25(
    model_support,
    gap,
    odds,
):
    model_support = float(model_support)
    gap = float(gap)
    odds = float(odds)

    if model_support >= 0.65:
        tier = "HIGH_TRUST"
    elif gap >= 0.15:
        tier = "MEDIUM_TRUST"
    else:
        tier = "BASE"

    risk_price = (
        1.80 <= odds < 2.20
    )

    return tier, risk_price


def classify_btts(model_support):
    return (
        "HIGH_TRUST"
        if float(model_support) >= 0.60
        else "BASE"
    )


def selected_odds(row, market):
    if market == "OU25":
        return float(
            row["ou25_odds_over"]
            if row["ou25_selected_side"]
            == "OVER"
            else row["ou25_odds_under"]
        )

    return float(
        row["btts_odds_yes"]
        if row["btts_selected_side"]
        == "YES"
        else row["btts_odds_no"]
    )


def collect():
    with locked():
        freeze, digest = load_freeze()

        frozen_at = parse_dt(
            freeze["frozen_at"]
        )

        matrix = read_jsonl(MATRIX)

        existing_rows = read_jsonl(
            CANDIDATES
        )
        existing = {
            int(r["match_id"])
            for r in existing_rows
        }

        counters = {
            "matrix_rows": len(matrix),
            "existing": len(existing_rows),
            "new": 0,
            "before_or_at_freeze": 0,
            "kickoff_before_or_at_freeze": 0,
            "already_collected": 0,
            "temporal_failure": 0,
        }

        tier_counts = {}

        for row in matrix:
            match_id = int(
                row["match_id"]
            )

            if match_id in existing:
                counters[
                    "already_collected"
                ] += 1
                continue

            source_created = parse_dt(
                row[
                    "m17d_candidate_created_at"
                ]
            )

            kickoff = parse_dt(
                row["kickoff"]
            )
            feature_asof = parse_dt(
                row["feature_asof"]
            )

            if source_created <= frozen_at:
                counters[
                    "before_or_at_freeze"
                ] += 1
                continue

            if kickoff <= frozen_at:
                counters[
                    "kickoff_before_or_at_freeze"
                ] += 1
                continue

            if not (
                feature_asof
                <= source_created
                < kickoff
            ):
                counters[
                    "temporal_failure"
                ] += 1
                continue

            ou_odds = selected_odds(
                row,
                "OU25",
            )
            btts_odds = selected_odds(
                row,
                "BTTS",
            )

            ou_tier, risk_price = (
                classify_ou25(
                    row[
                        "ou25_model_support"
                    ],
                    row["ou25_gap"],
                    ou_odds,
                )
            )

            btts_tier = classify_btts(
                row[
                    "btts_model_support"
                ]
            )

            candidate = {
                "schema_version": 1,
                "experiment": EXPERIMENT,
                "freeze_sha256": digest,

                "match_id": match_id,
                "kickoff": row["kickoff"],
                "feature_asof":
                    row["feature_asof"],
                "source_candidate_created_at":
                    row[
                        "m17d_candidate_created_at"
                    ],
                "candidate_created_at":
                    utcnow().isoformat(),

                "goal_snapshot_id":
                    row["goal_snapshot_id"],

                "ou25_tier": ou_tier,
                "ou25_risk_price":
                    risk_price,
                "ou25_selected_side":
                    row[
                        "ou25_selected_side"
                    ],
                "ou25_model_support":
                    row[
                        "ou25_model_support"
                    ],
                "ou25_market_support":
                    row[
                        "ou25_market_support"
                    ],
                "ou25_gap":
                    row["ou25_gap"],
                "ou25_abs_disagreement":
                    row[
                        "ou25_abs_disagreement"
                    ],
                "ou25_odds": ou_odds,

                "btts_tier": btts_tier,
                "btts_selected_side":
                    row[
                        "btts_selected_side"
                    ],
                "btts_model_support":
                    row[
                        "btts_model_support"
                    ],
                "btts_market_support":
                    row[
                        "btts_market_support"
                    ],
                "btts_gap":
                    row["btts_gap"],
                "btts_abs_disagreement":
                    row[
                        "btts_abs_disagreement"
                    ],
                "btts_odds": btts_odds,

                "cross_market_coherence_residual":
                    row[
                        "cross_market_coherence_residual"
                    ],

                "goal_route":
                    row["goal_route"],
                "goal_route_reason":
                    row[
                        "goal_route_reason"
                    ],
            }

            append_jsonl(
                CANDIDATES,
                candidate,
            )
            existing.add(match_id)
            counters["new"] += 1

            for label in (
                f"OU25:{ou_tier}",
                (
                    "OU25:RISK_PRICE"
                    if risk_price
                    else "OU25:NO_RISK_PRICE"
                ),
                f"BTTS:{btts_tier}",
            ):
                tier_counts[label] = (
                    tier_counts.get(
                        label,
                        0,
                    )
                    + 1
                )

        return counters, tier_counts


def actual_ou25(home, away):
    return (
        "OVER"
        if int(home) + int(away) > 2
        else "UNDER"
    )


def actual_btts(home, away):
    return (
        "YES"
        if int(home) > 0
        and int(away) > 0
        else "NO"
    )


def settle():
    with locked():
        _, digest = load_freeze()

        candidates = read_jsonl(
            CANDIDATES
        )
        settlements = read_jsonl(
            SETTLEMENTS
        )

        settled_ids = {
            int(r["match_id"])
            for r in settlements
        }

        counters = {
            "existing": len(
                settlements
            ),
            "new": 0,
            "finished": 0,
            "void": 0,
            "pending": 0,
        }

        for row in candidates:
            match_id = int(
                row["match_id"]
            )

            if match_id in settled_ids:
                continue

            match = (
                Match.objects
                .filter(pk=match_id)
                .first()
            )

            if match is None:
                counters["pending"] += 1
                continue

            status = str(
                match.status or ""
            ).lower()

            if status in {
                "cancelled",
                "canceled",
                "postponed",
                "abandoned",
            }:
                settlement = {
                    "schema_version": 1,
                    "experiment": EXPERIMENT,
                    "freeze_sha256": digest,
                    "match_id": match_id,
                    "status": "void",
                    "settled_at":
                        utcnow().isoformat(),
                }

                append_jsonl(
                    SETTLEMENTS,
                    settlement,
                )
                settled_ids.add(match_id)
                counters["new"] += 1
                counters["void"] += 1
                continue

            if (
                status != "finished"
                or match.home_score
                is None
                or match.away_score
                is None
            ):
                counters["pending"] += 1
                continue

            home = int(
                match.home_score
            )
            away = int(
                match.away_score
            )

            ou_actual = actual_ou25(
                home,
                away,
            )
            btts_actual = actual_btts(
                home,
                away,
            )

            ou_hit = (
                row[
                    "ou25_selected_side"
                ]
                == ou_actual
            )
            btts_hit = (
                row[
                    "btts_selected_side"
                ]
                == btts_actual
            )

            settlement = {
                "schema_version": 1,
                "experiment": EXPERIMENT,
                "freeze_sha256": digest,

                "match_id": match_id,
                "status": "finished",
                "settled_at":
                    utcnow().isoformat(),

                "home_goals": home,
                "away_goals": away,
                "total_goals":
                    home + away,

                "actual_ou25":
                    ou_actual,
                "actual_btts":
                    btts_actual,

                "ou25_tier":
                    row["ou25_tier"],
                "ou25_risk_price":
                    row[
                        "ou25_risk_price"
                    ],
                "ou25_selected_side":
                    row[
                        "ou25_selected_side"
                    ],
                "ou25_odds":
                    row["ou25_odds"],
                "ou25_hit": ou_hit,
                "ou25_profit_units": (
                    float(
                        row["ou25_odds"]
                    ) - 1.0
                    if ou_hit
                    else -1.0
                ),

                "btts_tier":
                    row["btts_tier"],
                "btts_selected_side":
                    row[
                        "btts_selected_side"
                    ],
                "btts_odds":
                    row["btts_odds"],
                "btts_hit": btts_hit,
                "btts_profit_units": (
                    float(
                        row["btts_odds"]
                    ) - 1.0
                    if btts_hit
                    else -1.0
                ),
            }

            append_jsonl(
                SETTLEMENTS,
                settlement,
            )
            settled_ids.add(match_id)

            counters["new"] += 1
            counters["finished"] += 1

        return counters


def metrics(rows, hit_field, profit_field):
    n = len(rows)

    if not n:
        return {
            "n": 0,
            "hits": 0,
            "accuracy": None,
            "roi": None,
        }

    hits = sum(
        bool(r[hit_field])
        for r in rows
    )

    profit = sum(
        float(r[profit_field])
        for r in rows
    )

    return {
        "n": n,
        "hits": hits,
        "accuracy": hits / n,
        "roi": profit / n,
    }


def report():
    with locked():
        freeze, digest = load_freeze()

        candidates = read_jsonl(
            CANDIDATES
        )
        settlements = read_jsonl(
            SETTLEMENTS
        )

        finished = [
            r for r in settlements
            if r.get("status")
            == "finished"
        ]

        void = [
            r for r in settlements
            if r.get("status")
            == "void"
        ]

        def filt(field, value):
            return [
                r for r in finished
                if r.get(field) == value
            ]

        ou = {
            "ALL": metrics(
                finished,
                "ou25_hit",
                "ou25_profit_units",
            ),
            "HIGH_TRUST": metrics(
                filt(
                    "ou25_tier",
                    "HIGH_TRUST",
                ),
                "ou25_hit",
                "ou25_profit_units",
            ),
            "MEDIUM_TRUST": metrics(
                filt(
                    "ou25_tier",
                    "MEDIUM_TRUST",
                ),
                "ou25_hit",
                "ou25_profit_units",
            ),
            "BASE": metrics(
                filt(
                    "ou25_tier",
                    "BASE",
                ),
                "ou25_hit",
                "ou25_profit_units",
            ),
            "RISK_PRICE": metrics(
                [
                    r for r in finished
                    if r.get(
                        "ou25_risk_price"
                    )
                ],
                "ou25_hit",
                "ou25_profit_units",
            ),
        }

        btts = {
            "ALL": metrics(
                finished,
                "btts_hit",
                "btts_profit_units",
            ),
            "HIGH_TRUST": metrics(
                filt(
                    "btts_tier",
                    "HIGH_TRUST",
                ),
                "btts_hit",
                "btts_profit_units",
            ),
            "BASE": metrics(
                filt(
                    "btts_tier",
                    "BASE",
                ),
                "btts_hit",
                "btts_profit_units",
            ),
        }

        checkpoints = freeze[
            "prospective_contract"
        ].get(
            "checkpoints",
            [100, 250, 500],
        )

        data = {
            "schema_version": 1,
            "experiment": EXPERIMENT,
            "freeze_sha256": digest,
            "population": {
                "candidates":
                    len(candidates),
                "settlements":
                    len(settlements),
                "finished":
                    len(finished),
                "void": len(void),
                "unsettled": (
                    len(candidates)
                    - len(settlements)
                ),
            },
            "OU25": ou,
            "BTTS": btts,
            "checkpoints": {
                str(n): (
                    "REACHED"
                    if len(finished) >= n
                    else "COLLECTING"
                )
                for n in checkpoints
            },
        }

        REPORT_JSON.write_text(
            json.dumps(
                data,
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

        def fmt(metric):
            if metric["n"] == 0:
                return "N=0 ACC=n/a ROI=n/a"

            return (
                f"N={metric['n']} "
                f"ACC={metric['accuracy']:.2%} "
                f"ROI={metric['roi']:.2%}"
            )

        lines = [
            (
                "MAGICSCORE CANDIDATE MATRIX "
                "PREDICTABILITY ROUTER v1"
            ),
            "",
            (
                "PROSPECTIVE_ONLY / "
                "NO THRESHOLD TUNING / "
                "NO PRODUCT USE"
            ),
            "",
            "POPULATION",
            (
                f"candidates: "
                f"{len(candidates)}"
            ),
            (
                f"settlements: "
                f"{len(settlements)}"
            ),
            (
                f"finished: "
                f"{len(finished)}"
            ),
            f"void: {len(void)}",
            (
                "unsettled: "
                f"{len(candidates)-len(settlements)}"
            ),
            "",
            "OU25",
        ]

        for key in (
            "ALL",
            "HIGH_TRUST",
            "MEDIUM_TRUST",
            "BASE",
            "RISK_PRICE",
        ):
            lines.append(
                f"{key:<14} {fmt(ou[key])}"
            )

        lines += [
            "",
            "BTTS",
        ]

        for key in (
            "ALL",
            "HIGH_TRUST",
            "BASE",
        ):
            lines.append(
                f"{key:<14} {fmt(btts[key])}"
            )

        lines += [
            "",
            "CHECKPOINTS",
        ]

        for n in checkpoints:
            lines.append(
                f"N={n}: "
                f"{data['checkpoints'][str(n)]} "
                f"(finished={len(finished)})"
            )

        REPORT_TXT.write_text(
            "\n".join(lines) + "\n",
            encoding="utf-8",
        )

        return data
