"""Prospective frozen M15 Double Chance shadow."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import joblib
import numpy as np
from django.core.management.base import CommandError
from django.db.models import F
from django.utils import timezone

from predictions.services.model_arena.double_chance_m15 import (
    OffsetDoubleChanceModel,
    dc_hit,
    dc_probability,
    no_vig_1x2,
    poisson_dc_probability,
)


ROOT = Path("artifacts/model_arena/double_chance_m15_v1")

FREEZE_PATH = ROOT / "m15_prospective_freeze.json"
FREEZE_SHA_PATH = ROOT / "m15_prospective_freeze.sha256"

CANDIDATES_PATH = ROOT / "m15_prospective_candidates.jsonl"
SETTLEMENTS_PATH = ROOT / "m15_prospective_settlements.jsonl"
SELECTIONS_PATH = ROOT / "m15_prospective_daily_selections.jsonl"
FINALIZED_DAYS_PATH = ROOT / "m15_prospective_finalized_days.jsonl"

CURRENT_STATUS_PATH = ROOT / "m15_current_day_status.json"
REPORT_JSON_PATH = ROOT / "m15_prospective_report.json"
REPORT_TXT_PATH = ROOT / "m15_prospective_report.txt"

KYIV = ZoneInfo("Europe/Kyiv")

PRIMARY_MIN = 1.40
PRIMARY_MAX = 2.50
SHADOW_MAX = 3.00

TOP_K = (1, 3, 5, 10, 20)
FLOORS = (.55, .60, .65, .70, .75, .80, .85, .90)
CHECKPOINTS = (50, 100, 250, 500, 1000)

MODELS = {
    "MARKET": "market_probability",
    "M15": "m15_probability",
}


def sha256(path):
    h = hashlib.sha256()

    with Path(path).open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def read_json(path):
    return json.loads(
        Path(path).read_text(encoding="utf-8")
    )


def read_jsonl(path):
    path = Path(path)

    if not path.is_file():
        return []

    with path.open("r", encoding="utf-8") as stream:
        return [
            json.loads(line)
            for line in stream
            if line.strip()
        ]


def append_jsonl(path, rows):
    rows = list(rows)

    if not rows:
        return

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )


def atomic_json(path, data):
    path = Path(path)

    tmp = path.with_suffix(
        path.suffix + ".tmp"
    )

    tmp.write_text(
        json.dumps(
            data,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    tmp.replace(path)


def local_date(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)

    return (
        value.astimezone(KYIV)
        .date()
        .isoformat()
    )


def load_freeze():
    if not FREEZE_PATH.is_file():
        raise CommandError(
            f"Missing M15 freeze: {FREEZE_PATH}"
        )

    if not FREEZE_SHA_PATH.is_file():
        raise CommandError(
            f"Missing M15 freeze SHA: {FREEZE_SHA_PATH}"
        )

    expected = FREEZE_SHA_PATH.read_text(
        encoding="utf-8"
    ).strip()

    actual = sha256(FREEZE_PATH)

    if expected != actual:
        raise CommandError(
            "M15 freeze hash mismatch"
        )

    freeze = read_json(FREEZE_PATH)

    if (
        freeze.get("experiment")
        != "m15_double_chance_shadow_v1"
    ):
        raise CommandError(
            "Unexpected M15 freeze"
        )

    if float(
        freeze["odds"]["hard_minimum"]
    ) != 1.40:
        raise CommandError(
            "Frozen M15 minimum odds is not 1.40"
        )

    return freeze, actual


def load_models():
    freeze, freeze_hash = load_freeze()

    model_path = Path(
        freeze["model"]["path"]
    )

    if sha256(model_path) != freeze["model"]["sha256"]:
        raise CommandError(
            "Frozen M15 model hash mismatch"
        )

    m15 = joblib.load(model_path)

    if not isinstance(
        m15,
        OffsetDoubleChanceModel,
    ):
        raise CommandError(
            "Unexpected frozen M15 model type"
        )

    manifest_path = Path(
        freeze["manifest"]["path"]
    )

    if sha256(manifest_path) != freeze["manifest"]["sha256"]:
        raise CommandError(
            "Frozen M15 manifest hash mismatch"
        )

    manifest = read_json(manifest_path)

    m2info = manifest["m2b_artifact"]
    m2path = Path(m2info["path"])

    if sha256(m2path) != m2info["sha256"]:
        raise CommandError(
            "Frozen M2b model hash mismatch"
        )

    m2b = joblib.load(m2path)

    return freeze, freeze_hash, m15, m2b


def _walk_bookmakers(obj):
    if isinstance(obj, dict):
        bookmakers = obj.get("bookmakers")

        if isinstance(bookmakers, list):
            yield bookmakers

        for value in obj.values():
            yield from _walk_bookmakers(value)

    elif isinstance(obj, list):
        for value in obj:
            yield from _walk_bookmakers(value)


def _x12_outcome(value):
    value = str(value or "").strip().upper()

    mapping = {
        "HOME": "H",
        "H": "H",
        "1": "H",
        "DRAW": "D",
        "D": "D",
        "X": "D",
        "AWAY": "A",
        "A": "A",
        "2": "A",
    }

    return mapping.get(value)


def _dc_outcome(value):
    value = (
        str(value or "")
        .strip()
        .upper()
        .replace(" ", "")
        .replace("OR", "/")
        .replace("-", "/")
    )

    mapping = {
        "1X": "1X",
        "HOME/DRAW": "1X",
        "HOME//DRAW": "1X",

        "12": "12",
        "HOME/AWAY": "12",
        "HOME//AWAY": "12",

        "X2": "X2",
        "DRAW/AWAY": "X2",
        "DRAW//AWAY": "X2",
    }

    return mapping.get(value)


def extract_double_chance(raw_data):
    """
    Extract:
      - complete H/D/A Match Winner market
      - available Double Chance prices

    Fair DC probabilities come from no-vig H/D/A.
    Bet price remains real Double Chance median odds.
    """
    if isinstance(raw_data, str):
        try:
            raw_data = json.loads(raw_data)
        except json.JSONDecodeError:
            return None

    x12_quotes = defaultdict(dict)
    dc_quotes = defaultdict(dict)

    for bookmakers in _walk_bookmakers(raw_data):
        for bookmaker in bookmakers:
            if not isinstance(bookmaker, dict):
                continue

            bookmaker_id = str(
                bookmaker.get("id")
                or bookmaker.get("name")
                or "UNKNOWN"
            )

            bets = bookmaker.get("bets")

            if not isinstance(bets, list):
                continue

            for bet in bets:
                if not isinstance(bet, dict):
                    continue

                name = str(
                    bet.get("name") or ""
                ).strip().upper()

                values = bet.get("values")

                if not isinstance(values, list):
                    continue

                is_x12 = name in {
                    "MATCH WINNER",
                    "1X2",
                    "MATCH RESULT",
                }

                is_dc = (
                    name == "DOUBLE CHANCE"
                )

                if not is_x12 and not is_dc:
                    continue

                for item in values:
                    if not isinstance(item, dict):
                        continue

                    try:
                        odds = float(item.get("odd"))
                    except (TypeError, ValueError):
                        continue

                    if (
                        not np.isfinite(odds)
                        or odds <= 1.0
                    ):
                        continue

                    if is_x12:
                        outcome = _x12_outcome(
                            item.get("value")
                        )

                        if outcome:
                            x12_quotes[outcome][bookmaker_id] = odds

                    else:
                        outcome = _dc_outcome(
                            item.get("value")
                        )

                        if outcome:
                            dc_quotes[outcome][bookmaker_id] = odds

    if not all(
        x12_quotes[outcome]
        for outcome in ("H", "D", "A")
    ):
        return None

    if not any(
        dc_quotes[outcome]
        for outcome in ("1X", "12", "X2")
    ):
        return None

    x12 = {}

    for outcome in ("H", "D", "A"):
        prices = list(
            x12_quotes[outcome].values()
        )

        x12[outcome] = {
            "median_odds": float(median(prices)),
            "best_odds": float(max(prices)),
            "bookmaker_count": len(prices),
        }

    p_h, p_d, p_a = no_vig_1x2(
        x12["H"]["median_odds"],
        x12["D"]["median_odds"],
        x12["A"]["median_odds"],
    )

    dc = {}

    for outcome in ("1X", "12", "X2"):
        prices = list(
            dc_quotes[outcome].values()
        )

        if not prices:
            continue

        dc[outcome] = {
            "median_odds": float(median(prices)),
            "best_odds": float(max(prices)),
            "bookmaker_count": len(prices),
            "market_probability": float(
                dc_probability(
                    p_h,
                    p_d,
                    p_a,
                    outcome,
                )
            ),
        }

    return {
        "p_home": p_h,
        "p_draw": p_d,
        "p_away": p_a,
        "1x2": x12,
        "dc": dc,
    }


def candidate_key(row):
    return (
        int(row["match_id"]),
        row["outcome"],
    )


def collect():
    # Django-dependent imports stay lazy for standalone unit tests.
    from predictions.models import ApiFootballOddsSnapshot
    from predictions.services.model_arena.btts_m13_shadow import (
        rebuild_m2b_features,
    )
    from predictions.services.model_arena.models.poisson_context import (
        predict_lambdas,
    )

    freeze, freeze_hash, m15, m2b = load_models()

    now = timezone.now()
    frozen_at = datetime.fromisoformat(
        freeze["created_at"]
    )

    if now <= frozen_at:
        raise CommandError(
            "Current time is not after M15 freeze"
        )

    existing = {
        candidate_key(row)
        for row in read_jsonl(CANDIDATES_PATH)
    }

    snapshots = list(
        ApiFootballOddsSnapshot.objects
        .select_related("match")
        .filter(
            snapshot_label="T24",
            available=True,
            kickoff__gt=now,
            captured_at__lt=F("kickoff"),
            source_updated_at__lt=F("kickoff"),
        )
        .order_by(
            "kickoff",
            "match_id",
        )
    )

    reasons = defaultdict(int)
    markets = {}

    for snapshot in snapshots:
        parsed = extract_double_chance(
            snapshot.raw_data
        )

        if parsed is None:
            reasons["missing_1x2_or_dc"] += 1
            continue

        eligible = []

        for outcome, side in parsed["dc"].items():
            odds = float(
                side["median_odds"]
            )

            if (
                PRIMARY_MIN
                <= odds
                <= SHADOW_MAX
                and (
                    int(snapshot.match_id),
                    outcome,
                )
                not in existing
            ):
                eligible.append(outcome)

        if not eligible:
            reasons[
                "no_new_candidate_ge_140"
            ] += 1
            continue

        markets[int(snapshot.match_id)] = (
            snapshot,
            parsed,
            eligible,
        )

    if not markets:
        return {
            "snapshots_scanned": len(snapshots),
            "matches_scored": 0,
            "new_candidates": 0,
            "history_n": 0,
            "reasons": dict(reasons),
        }

    matches = [
        data[0].match
        for _, data in sorted(markets.items())
    ]

    history_n, features, targets = rebuild_m2b_features(
        matches,
        now,
    )

    if len(targets) == 0:
        raise CommandError(
            "No M2b prospective feature rows"
        )

    lambda_home, lambda_away = predict_lambdas(
        m2b,
        features,
    )

    lambdas = {
        int(target.match_id): (
            float(lambda_home[i]),
            float(lambda_away[i]),
        )
        for i, target in enumerate(targets)
    }

    rows = []

    for match_id in sorted(markets):
        if match_id not in lambdas:
            reasons["missing_m2b_features"] += 1
            continue

        snapshot, parsed, outcomes = markets[
            match_id
        ]

        lh, la = lambdas[match_id]

        for outcome in outcomes:
            side = parsed["dc"][outcome]

            odds = float(
                side["median_odds"]
            )

            market_probability = float(
                side["market_probability"]
            )

            m2b_probability = float(
                poisson_dc_probability(
                    lh,
                    la,
                    outcome,
                )
            )

            band = (
                "PRIMARY"
                if odds < PRIMARY_MAX
                else "SHADOW"
            )

            row = {
                "schema_version": 1,
                "experiment": "m15_double_chance_shadow_v1",

                "freeze_sha256": freeze_hash,

                "candidate_created_at": now.isoformat(),
                "scoring_time": now.isoformat(),

                "match_id": match_id,
                "kickoff": snapshot.kickoff.isoformat(),
                "local_date": local_date(snapshot.kickoff),

                "outcome": outcome,
                "band": band,

                "median_odds": odds,
                "best_odds": float(
                    side["best_odds"]
                ),
                "bookmaker_count": int(
                    side["bookmaker_count"]
                ),

                "market_probability": market_probability,

                "m2b_lambda_home": lh,
                "m2b_lambda_away": la,
                "m2b_dc_probability": m2b_probability,
                "m2b_market_edge": (
                    m2b_probability
                    - market_probability
                ),

                "snapshot_id": snapshot.pk,
                "captured_at": (
                    snapshot.captured_at.isoformat()
                    if snapshot.captured_at
                    else None
                ),
                "source_updated_at": (
                    snapshot.source_updated_at.isoformat()
                    if snapshot.source_updated_at
                    else None
                ),

                "hours_to_kickoff": float(
                    (
                        snapshot.kickoff - now
                    ).total_seconds()
                    / 3600.0
                ),
            }

            rows.append(row)

    if not rows:
        return {
            "snapshots_scanned": len(snapshots),
            "matches_scored": 0,
            "new_candidates": 0,
            "history_n": history_n,
            "reasons": dict(reasons),
        }

    probabilities = m15.predict_proba(rows)

    for row, probability in zip(
        rows,
        probabilities,
    ):
        row["m15_probability"] = float(
            probability
        )

        row["market_ev"] = float(
            row["market_probability"]
            * row["median_odds"]
            - 1.0
        )

        row["m15_ev"] = float(
            row["m15_probability"]
            * row["median_odds"]
            - 1.0
        )

    rows.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
            row["outcome"],
        )
    )

    append_jsonl(
        CANDIDATES_PATH,
        rows,
    )

    finalize_completed_days(now)
    write_current_status(now)

    return {
        "snapshots_scanned": len(snapshots),
        "matches_scored": len(
            {row["match_id"] for row in rows}
        ),
        "new_candidates": len(rows),
        "history_n": history_n,
        "reasons": dict(reasons),
    }


def settle():
    from football.models import Match

    candidates = read_jsonl(
        CANDIDATES_PATH
    )
    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )

    settled = {
        candidate_key(row)
        for row in settlements
    }

    pending = [
        row
        for row in candidates
        if candidate_key(row)
        not in settled
    ]

    ids = {
        int(row["match_id"])
        for row in pending
    }

    matches = {
        int(row["id"]): row
        for row in (
            Match.objects
            .filter(
                id__in=ids,
                status="finished",
                home_score__isnull=False,
                away_score__isnull=False,
            )
            .values(
                "id",
                "home_score",
                "away_score",
            )
        )
    }

    now = timezone.now()
    new_rows = []

    for row in pending:
        match = matches.get(
            int(row["match_id"])
        )

        if match is None:
            continue

        hit = dc_hit(
            match["home_score"],
            match["away_score"],
            row["outcome"],
        )

        odds = float(
            row["median_odds"]
        )

        new_rows.append({
            "schema_version": 1,
            "experiment": "m15_double_chance_shadow_v1",
            "match_id": int(row["match_id"]),
            "outcome": row["outcome"],
            "settled_at": now.isoformat(),
            "home_goals": int(match["home_score"]),
            "away_goals": int(match["away_score"]),
            "hit": int(hit),
            "frozen_odds": odds,
            "profit_units": (
                odds - 1.0
                if hit
                else -1.0
            ),
        })

    append_jsonl(
        SETTLEMENTS_PATH,
        new_rows,
    )

    return {
        "new_settlements": len(new_rows),
        "pending": len(pending) - len(new_rows),
    }


def one_per_match(rows, probability_key):
    by_match = defaultdict(list)

    ev_key = {
        "market_probability": "market_ev",
        "m15_probability": "m15_ev",
    }[
        probability_key
    ]

    for row in rows:
        by_match[
            int(row["match_id"])
        ].append(row)

    chosen = []

    for match_id in sorted(by_match):
        ranked = sorted(
            by_match[match_id],
            key=lambda row: (
                -float(row[probability_key]),
                -float(row[ev_key]),
                row["outcome"],
            ),
        )

        chosen.append(
            ranked[0]
        )

    return chosen


def policy_rows(day_rows, model, probability_key):
    ranked = sorted(
        one_per_match(
            day_rows,
            probability_key,
        ),
        key=lambda row: (
            -float(row[probability_key]),
            int(row["match_id"]),
            row["outcome"],
        ),
    )

    result = []

    for k in TOP_K:
        for rank, row in enumerate(
            ranked[:k],
            1,
        ):
            result.append(
                (
                    f"{model}_TOP{k}",
                    rank,
                    row,
                )
            )

    for floor in FLOORS:
        picks = [
            row
            for row in ranked
            if float(
                row[probability_key]
            )
            >= floor
        ]

        name = (
            f"{model}_P"
            f"{int(round(floor * 100))}"
        )

        for rank, row in enumerate(
            picks,
            1,
        ):
            result.append(
                (
                    name,
                    rank,
                    row,
                )
            )

    return result


def finalize_completed_days(now=None):
    now = now or timezone.now()

    today = (
        now.astimezone(KYIV)
        .date()
        .isoformat()
    )

    candidates = [
        row
        for row in read_jsonl(
            CANDIDATES_PATH
        )
        if row["band"] == "PRIMARY"
    ]

    finalized = read_jsonl(
        FINALIZED_DAYS_PATH
    )

    done = {
        row["local_date"]
        for row in finalized
    }

    days = sorted({
        row["local_date"]
        for row in candidates
        if (
            row["local_date"] < today
            and row["local_date"] not in done
        )
    })

    if not days:
        return 0

    selections = []
    day_rows_out = []

    for day in days:
        rows = [
            row
            for row in candidates
            if row["local_date"] == day
        ]

        counts = defaultdict(int)

        for model, probability_key in MODELS.items():
            for policy, rank, row in policy_rows(
                rows,
                model,
                probability_key,
            ):
                selections.append({
                    "schema_version": 1,
                    "experiment": "m15_double_chance_shadow_v1",
                    "policy": policy,
                    "model": model,
                    "local_date": day,
                    "rank_in_day": rank,
                    "finalized_at": now.isoformat(),

                    "match_id": int(row["match_id"]),
                    "kickoff": row["kickoff"],
                    "outcome": row["outcome"],

                    "frozen_odds": float(
                        row["median_odds"]
                    ),
                    "probability": float(
                        row[probability_key]
                    ),

                    "market_probability": float(
                        row["market_probability"]
                    ),
                    "m15_probability": float(
                        row["m15_probability"]
                    ),

                    "freeze_sha256": row[
                        "freeze_sha256"
                    ],
                })

                counts[policy] += 1

        day_rows_out.append({
            "schema_version": 1,
            "experiment": "m15_double_chance_shadow_v1",
            "local_date": day,
            "finalized_at": now.isoformat(),
            "candidate_rows": len(rows),
            "unique_matches": len({
                int(row["match_id"])
                for row in rows
            }),
            "policy_counts": dict(counts),
        })

    append_jsonl(
        SELECTIONS_PATH,
        selections,
    )

    append_jsonl(
        FINALIZED_DAYS_PATH,
        day_rows_out,
    )

    return len(days)


def write_current_status(now=None):
    now = now or timezone.now()

    today = (
        now.astimezone(KYIV)
        .date()
        .isoformat()
    )

    rows = [
        row
        for row in read_jsonl(
            CANDIDATES_PATH
        )
        if (
            row["band"] == "PRIMARY"
            and row["local_date"] == today
        )
    ]

    policies = {}

    for model, key in MODELS.items():
        one = sorted(
            one_per_match(rows, key),
            key=lambda row: (
                -float(row[key]),
                int(row["match_id"]),
            ),
        )

        model_data = {}

        for k in TOP_K:
            picks = one[:k]

            model_data[f"TOP{k}"] = {
                "count": len(picks),
                "weakest_probability": (
                    min(
                        float(row[key])
                        for row in picks
                    )
                    if picks
                    else None
                ),
            }

        for floor in FLOORS:
            name = (
                f"P{int(round(floor * 100))}"
            )

            model_data[name] = {
                "count": sum(
                    float(row[key]) >= floor
                    for row in one
                )
            }

        policies[model] = model_data

    status = {
        "experiment": "m15_double_chance_shadow_v1",
        "local_date": today,
        "status": "LIVE_NOT_FINALIZED",
        "candidate_rows": len(rows),
        "unique_matches": len({
            int(row["match_id"])
            for row in rows
        }),
        "outcomes": {
            outcome: sum(
                row["outcome"] == outcome
                for row in rows
            )
            for outcome in ("1X", "12", "X2")
        },
        "policies": policies,
        "updated_at": now.isoformat(),
    }

    atomic_json(
        CURRENT_STATUS_PATH,
        status,
    )

    return status


def checkpoint(n):
    for value in CHECKPOINTS:
        if n < value:
            return {
                "current": n,
                "next": value,
                "status": (
                    "INSUFFICIENT_PROSPECTIVE_SAMPLE"
                    if n < 50
                    else "CHECKPOINT_IN_PROGRESS"
                ),
            }

    return {
        "current": n,
        "next": None,
        "status": "MAX_CHECKPOINT_REACHED",
    }


def policy_stats(rows, settlement_by_key):
    settled = []

    for row in rows:
        result = settlement_by_key.get(
            (
                int(row["match_id"]),
                row["outcome"],
            )
        )

        if result is None:
            continue

        item = dict(row)
        item["hit"] = int(
            result["hit"]
        )
        item["profit_units"] = float(
            result["profit_units"]
        )

        settled.append(item)

    if not settled:
        return {
            "selected": len(rows),
            "settled": 0,
            "pending": len(rows),
            "accuracy": None,
            "mean_probability": None,
            "average_odds": None,
            "profit_units": 0.0,
            "roi": None,
            "checkpoint": checkpoint(0),
        }

    profit = sum(
        row["profit_units"]
        for row in settled
    )

    n = len(settled)

    return {
        "selected": len(rows),
        "settled": n,
        "pending": len(rows) - n,
        "accuracy": float(np.mean([
            row["hit"]
            for row in settled
        ])),
        "mean_probability": float(np.mean([
            row["probability"]
            for row in settled
        ])),
        "average_odds": float(np.mean([
            row["frozen_odds"]
            for row in settled
        ])),
        "profit_units": float(profit),
        "roi": float(profit / n),
        "checkpoint": checkpoint(n),
    }


def build_report():
    freeze, freeze_hash = load_freeze()

    candidates = read_jsonl(
        CANDIDATES_PATH
    )
    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )
    selections = read_jsonl(
        SELECTIONS_PATH
    )
    finalized_days = read_jsonl(
        FINALIZED_DAYS_PATH
    )

    settlement_by_key = {
        candidate_key(row): row
        for row in settlements
    }

    policies = {}

    for policy in sorted({
        row["policy"]
        for row in selections
    } | {
        f"{model}_TOP{k}"
        for model in MODELS
        for k in TOP_K
    }):
        rows = [
            row
            for row in selections
            if row["policy"] == policy
        ]

        policies[policy] = policy_stats(
            rows,
            settlement_by_key,
        )

    return {
        "experiment": "m15_double_chance_shadow_v1",
        "freeze_created_at": freeze["created_at"],
        "freeze_sha256": freeze_hash,

        "hard_minimum_odds": 1.40,

        "counts": {
            "candidate_rows": len(candidates),
            "primary_rows": sum(
                row["band"] == "PRIMARY"
                for row in candidates
            ),
            "shadow_rows": sum(
                row["band"] == "SHADOW"
                for row in candidates
            ),
            "candidate_matches": len({
                int(row["match_id"])
                for row in candidates
            }),
            "settlements": len(settlements),
            "pending_candidates": (
                len(candidates)
                - len(settlements)
            ),
            "finalized_days": len(
                finalized_days
            ),
        },

        "policies": policies,

        "current_day": (
            read_json(CURRENT_STATUS_PATH)
            if CURRENT_STATUS_PATH.is_file()
            else None
        ),
    }


def report_text(report):
    lines = [
        "MAGICSCORE M15 DOUBLE CHANCE PROSPECTIVE SHADOW v1",
        "",
        f"FREEZE: {report['freeze_created_at']}",
        f"SHA256: {report['freeze_sha256']}",
        "HARD MINIMUM ODDS: 1.40",
        "",
        "COUNTS",
        (
            f"Candidates: "
            f"{report['counts']['candidate_rows']} | "
            f"PRIMARY={report['counts']['primary_rows']} | "
            f"SHADOW={report['counts']['shadow_rows']}"
        ),
        (
            f"Matches: "
            f"{report['counts']['candidate_matches']}"
        ),
        (
            f"Settled / pending: "
            f"{report['counts']['settlements']} / "
            f"{report['counts']['pending_candidates']}"
        ),
        (
            f"Finalized days: "
            f"{report['counts']['finalized_days']}"
        ),
        "",
        "FROZEN DAILY POLICIES",
        (
            "POLICY             SEL SETT PEND "
            "ACC       P     ODDS      ROI"
        ),
    ]

    for policy, item in sorted(
        report["policies"].items()
    ):
        def fmt(value, digits=4):
            return (
                "n/a"
                if value is None
                else f"{value:.{digits}f}"
            )

        lines.append(
            f"{policy:<18} "
            f"{item['selected']:4d} "
            f"{item['settled']:4d} "
            f"{item['pending']:4d} "
            f"{fmt(item['accuracy']):>7} "
            f"{fmt(item['mean_probability']):>7} "
            f"{fmt(item['average_odds'],3):>7} "
            f"{fmt(item['roi']):>8}"
        )

        cp = item["checkpoint"]

        lines.append(
            f"  checkpoint: "
            f"{cp['current']}/"
            f"{cp['next'] or 'done'} "
            f"{cp['status']}"
        )

    current = report.get("current_day")

    if current:
        lines += [
            "",
            "CURRENT DAY",
            (
                f"{current['local_date']} "
                f"{current['status']}"
            ),
            (
                f"Candidates: "
                f"{current['candidate_rows']} | "
                f"matches: "
                f"{current['unique_matches']}"
            ),
            (
                f"1X={current['outcomes']['1X']} "
                f"12={current['outcomes']['12']} "
                f"X2={current['outcomes']['X2']}"
            ),
        ]

        for model in ("MARKET", "M15"):
            p = current["policies"][model]

            lines.append(
                f"{model}: "
                f"TOP1={p['TOP1']['count']} "
                f"TOP3={p['TOP3']['count']} "
                f"TOP5={p['TOP5']['count']} "
                f"TOP10={p['TOP10']['count']} "
                f"TOP20={p['TOP20']['count']}"
            )

    return "\n".join(lines) + "\n"


def write_report():
    now = timezone.now()

    finalize_completed_days(now)
    write_current_status(now)

    report = build_report()

    atomic_json(
        REPORT_JSON_PATH,
        report,
    )

    REPORT_TXT_PATH.write_text(
        report_text(report),
        encoding="utf-8",
    )

    return report
