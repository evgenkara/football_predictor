"""Prospective-only shadow for frozen M14 O/U 2.5 selective hypothesis."""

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

from predictions.services.model_arena.market_residual_m10 import (
    probability_metrics,
)
from predictions.services.model_arena.totals_m14 import (
    OffsetTotalsModel,
    no_vig,
    poisson_total_probability,
    total_result,
)


ROOT = Path("artifacts/model_arena/totals_m14_v1")

FREEZE_PATH = ROOT / "m14_25_prospective_freeze.json"
FREEZE_SHA_PATH = ROOT / "m14_25_prospective_freeze.sha256"

CANDIDATES_PATH = ROOT / "m14_25_prospective_candidates.jsonl"
SETTLEMENTS_PATH = ROOT / "m14_25_prospective_settlements.jsonl"

DAILY_SELECTIONS_PATH = (
    ROOT / "m14_25_prospective_daily_selections.jsonl"
)
FINALIZED_DAYS_PATH = (
    ROOT / "m14_25_prospective_finalized_days.jsonl"
)

CURRENT_STATUS_PATH = (
    ROOT / "m14_25_current_day_status.json"
)

REPORT_JSON_PATH = (
    ROOT / "m14_25_prospective_report.json"
)
REPORT_TXT_PATH = (
    ROOT / "m14_25_prospective_report.txt"
)

KYIV = ZoneInfo("Europe/Kyiv")

LINE = 2.5
PRIMARY_MIN = 1.40
PRIMARY_MAX = 2.50

MODELS = {
    "MARKET": "market_probability",
    "M2B": "m2b_total_probability",
    "M14": "m14_probability",
}

TOP_K = (10, 20)
P_FLOOR = 0.65
CHECKPOINTS = (50, 100, 250, 500, 1000)


def sha256(path: Path) -> str:
    h = hashlib.sha256()

    with path.open("rb") as stream:
        for chunk in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            h.update(chunk)

    return h.hexdigest()


def _dt(value):
    if isinstance(value, datetime):
        return value

    return datetime.fromisoformat(
        str(value)
    )


def local_date(kickoff) -> str:
    return (
        _dt(kickoff)
        .astimezone(KYIV)
        .date()
        .isoformat()
    )


def read_json(path: Path):
    return json.loads(
        path.read_text(encoding="utf-8")
    )


def read_jsonl(path: Path):
    if not path.is_file():
        return []

    rows = []

    with path.open(
        "r",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            if line.strip():
                rows.append(
                    json.loads(line)
                )

    return rows


def append_jsonl(path: Path, rows):
    rows = list(rows)

    if not rows:
        return

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
        "a",
        encoding="utf-8",
    ) as stream:
        for row in rows:
            stream.write(
                json.dumps(
                    row,
                    sort_keys=True,
                    separators=(",", ":"),
                )
                + "\n"
            )


def atomic_json(path: Path, data):
    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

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


def load_freeze():
    if not FREEZE_PATH.is_file():
        raise CommandError(
            f"M14_25 freeze missing: {FREEZE_PATH}"
        )

    if not FREEZE_SHA_PATH.is_file():
        raise CommandError(
            f"M14_25 freeze sha missing: {FREEZE_SHA_PATH}"
        )

    expected = (
        FREEZE_SHA_PATH
        .read_text(encoding="utf-8")
        .strip()
    )

    actual = sha256(FREEZE_PATH)

    if actual != expected:
        raise CommandError(
            "M14_25 prospective freeze hash mismatch"
        )

    freeze = read_json(FREEZE_PATH)

    if (
        freeze.get("experiment")
        != "m14_25_selective_shadow_v1"
    ):
        raise CommandError(
            "Unexpected M14_25 freeze experiment"
        )

    if float(
        freeze.get("line", -1)
    ) != LINE:
        raise CommandError(
            "Unexpected frozen totals line"
        )

    return freeze, actual


def load_models():
    freeze, freeze_hash = load_freeze()

    model_info = freeze["model"]
    model_path = Path(
        model_info["path"]
    )

    if not model_path.is_file():
        raise CommandError(
            f"M14 model missing: {model_path}"
        )

    if sha256(model_path) != model_info["sha256"]:
        raise CommandError(
            "Frozen M14 model hash mismatch"
        )

    m14 = joblib.load(
        model_path
    )

    if not isinstance(
        m14,
        OffsetTotalsModel,
    ):
        raise CommandError(
            "Unexpected M14 model type"
        )

    if float(m14.line) != LINE:
        raise CommandError(
            "Frozen M14 model line mismatch"
        )

    manifest_path = Path(
        freeze["manifest"]["path"]
    )

    if sha256(
        manifest_path
    ) != freeze["manifest"]["sha256"]:
        raise CommandError(
            "M14 manifest hash mismatch"
        )

    manifest = read_json(
        manifest_path
    )

    m2info = manifest["m2b_artifact"]
    m2path = Path(
        m2info["path"]
    )

    if sha256(m2path) != m2info["sha256"]:
        raise CommandError(
            "Frozen M2b artifact hash mismatch"
        )

    m2b = joblib.load(
        m2path
    )

    return (
        freeze,
        freeze_hash,
        m14,
        m2b,
        manifest,
    )


def _walk_bookmaker_blocks(obj):
    """Yield bookmaker lists from arbitrary stored API-Football payload."""
    if isinstance(obj, dict):
        bookmakers = obj.get(
            "bookmakers"
        )

        if isinstance(
            bookmakers,
            list,
        ):
            yield bookmakers

        for value in obj.values():
            yield from _walk_bookmaker_blocks(
                value
            )

    elif isinstance(obj, list):
        for value in obj:
            yield from _walk_bookmaker_blocks(
                value
            )


def _parse_total_value(value):
    text = str(
        value or ""
    ).strip().upper()

    if text.startswith("OVER "):
        outcome = "OVER"
        rest = text[5:].strip()
    elif text.startswith("UNDER "):
        outcome = "UNDER"
        rest = text[6:].strip()
    else:
        return None

    try:
        line = float(rest)
    except (TypeError, ValueError):
        return None

    return outcome, line


def extract_ou25(raw_data):
    """Extract bookmaker-level O/U 2.5 and aggregate median/best odds."""
    if isinstance(
        raw_data,
        str,
    ):
        try:
            raw_data = json.loads(
                raw_data
            )
        except json.JSONDecodeError:
            return None

    quotes = {}

    for bookmakers in _walk_bookmaker_blocks(
        raw_data
    ):
        for bookmaker in bookmakers:
            if not isinstance(
                bookmaker,
                dict,
            ):
                continue

            bookmaker_id = str(
                bookmaker.get("id")
                or bookmaker.get("name")
                or "UNKNOWN"
            )

            bets = bookmaker.get(
                "bets"
            )

            if not isinstance(
                bets,
                list,
            ):
                continue

            for bet in bets:
                if not isinstance(
                    bet,
                    dict,
                ):
                    continue

                name = str(
                    bet.get("name")
                    or ""
                ).strip().upper()

                # Full-match totals only.
                if "TEAM" in name:
                    continue

                if not (
                    "OVER/UNDER" in name
                    or "TOTAL GOALS" in name
                ):
                    continue

                values = bet.get(
                    "values"
                )

                if not isinstance(
                    values,
                    list,
                ):
                    continue

                for item in values:
                    if not isinstance(
                        item,
                        dict,
                    ):
                        continue

                    parsed = _parse_total_value(
                        item.get("value")
                    )

                    if parsed is None:
                        continue

                    outcome, line = parsed

                    if line != LINE:
                        continue

                    try:
                        odds = float(
                            item.get("odd")
                        )
                    except (
                        TypeError,
                        ValueError,
                    ):
                        continue

                    if (
                        not np.isfinite(odds)
                        or odds <= 1.0
                    ):
                        continue

                    quotes[
                        (
                            bookmaker_id,
                            outcome,
                        )
                    ] = odds

    by_outcome = {
        "OVER": [],
        "UNDER": [],
    }

    for (
        _bookmaker,
        outcome,
    ), odds in quotes.items():
        by_outcome[
            outcome
        ].append(odds)

    if not (
        by_outcome["OVER"]
        and by_outcome["UNDER"]
    ):
        return None

    result = {}

    for outcome in (
        "OVER",
        "UNDER",
    ):
        values = sorted(
            by_outcome[outcome]
        )

        result[
            outcome
        ] = {
            "median_odds": float(
                median(values)
            ),
            "best_odds": float(
                max(values)
            ),
            "bookmaker_count": len(
                values
            ),
        }

    p_over, p_under = no_vig(
        result["OVER"][
            "median_odds"
        ],
        result["UNDER"][
            "median_odds"
        ],
    )

    result[
        "market_probability_over"
    ] = float(p_over)

    result[
        "market_probability_under"
    ] = float(p_under)

    return result


def _candidate_key(row):
    return (
        int(row["match_id"]),
        str(row["outcome"]),
    )


def _selection_key(row):
    return (
        row["policy"],
        row["local_date"],
        int(row["match_id"]),
    )


def collect():
    # Lazy Django-dependent imports keep pure helpers importable by
    # standalone pytest without requiring Django app initialization.
    from predictions.models import ApiFootballOddsSnapshot
    from predictions.services.model_arena.btts_m13_shadow import (
        rebuild_m2b_features,
    )
    from predictions.services.model_arena.models.poisson_context import (
        predict_lambdas,
    )

    (
        freeze,
        freeze_hash,
        m14,
        m2b,
        _manifest,
    ) = load_models()

    now = timezone.now()

    frozen_at = _dt(
        freeze["created_at"]
    )

    if now <= frozen_at:
        raise CommandError(
            "Current time is not after M14_25 freeze"
        )

    existing = {
        _candidate_key(row)
        for row in read_jsonl(
            CANDIDATES_PATH
        )
    }

    snapshots = list(
        ApiFootballOddsSnapshot.objects
        .select_related("match")
        .filter(
            snapshot_label="T24",
            available=True,
            kickoff__gt=now,
            captured_at__lt=F(
                "kickoff"
            ),
            source_updated_at__lt=F(
                "kickoff"
            ),
        )
        .order_by(
            "kickoff",
            "match_id",
        )
    )

    reasons = defaultdict(int)
    market_by_match = {}

    for snapshot in snapshots:
        if (
            snapshot.captured_at
            and snapshot.captured_at > now
        ):
            reasons[
                "captured_after_scoring"
            ] += 1
            continue

        if (
            snapshot.source_updated_at
            and snapshot.source_updated_at > now
        ):
            reasons[
                "source_updated_after_scoring"
            ] += 1
            continue

        market = extract_ou25(
            snapshot.raw_data
        )

        if market is None:
            reasons[
                "no_complete_ou25"
            ] += 1
            continue

        eligible_outcomes = []

        for outcome in (
            "OVER",
            "UNDER",
        ):
            odds = market[
                outcome
            ]["median_odds"]

            if (
                PRIMARY_MIN
                <= odds
                < PRIMARY_MAX
            ):
                eligible_outcomes.append(
                    outcome
                )

        if not eligible_outcomes:
            reasons[
                "no_primary_candidate"
            ] += 1
            continue

        new_outcomes = [
            outcome
            for outcome
            in eligible_outcomes
            if (
                int(
                    snapshot.match_id
                ),
                outcome,
            )
            not in existing
        ]

        if not new_outcomes:
            reasons[
                "already_frozen"
            ] += 1
            continue

        market_by_match[
            int(snapshot.match_id)
        ] = (
            snapshot,
            market,
            new_outcomes,
        )

    if not market_by_match:
        return {
            "snapshots_scanned": len(
                snapshots
            ),
            "matches_scored": 0,
            "new_candidates": 0,
            "history_n": 0,
            "reasons": dict(reasons),
        }

    matches = [
        item[0].match
        for _mid, item
        in sorted(
            market_by_match.items()
        )
    ]

    history_n, features, targets = (
        rebuild_m2b_features(
            matches,
            now,
        )
    )

    if len(targets) == 0:
        raise CommandError(
            "No M2b target rows built for M14_25"
        )

    lambda_home, lambda_away = (
        predict_lambdas(
            m2b,
            features,
        )
    )

    lambda_by_match = {
        int(target.match_id): (
            float(lambda_home[i]),
            float(lambda_away[i]),
        )
        for i, target
        in enumerate(targets)
    }

    new_rows = []

    for match_id in sorted(
        market_by_match
    ):
        if match_id not in lambda_by_match:
            reasons[
                "missing_m2b_features"
            ] += 1
            continue

        snapshot, market, outcomes = (
            market_by_match[
                match_id
            ]
        )

        lh, la = lambda_by_match[
            match_id
        ]

        for outcome in outcomes:
            side = market[
                outcome
            ]

            market_probability = (
                market[
                    "market_probability_over"
                ]
                if outcome == "OVER"
                else market[
                    "market_probability_under"
                ]
            )

            m2b_probability = (
                poisson_total_probability(
                    lh,
                    la,
                    LINE,
                    outcome,
                )
            )

            row = {
                "schema_version": 1,
                "experiment": (
                    "m14_25_selective_shadow_v1"
                ),
                "candidate_created_at": (
                    now.isoformat()
                ),
                "scoring_time": (
                    now.isoformat()
                ),
                "freeze_sha256": (
                    freeze_hash
                ),
                "match_id": (
                    match_id
                ),
                "kickoff": (
                    snapshot.kickoff
                    .isoformat()
                ),
                "local_date": (
                    local_date(
                        snapshot.kickoff
                    )
                ),
                "line": LINE,
                "outcome": outcome,
                "band": (
                    "PRIMARY_140_250"
                ),
                "median_odds": float(
                    side[
                        "median_odds"
                    ]
                ),
                "best_odds": float(
                    side[
                        "best_odds"
                    ]
                ),
                "bookmaker_count": int(
                    side[
                        "bookmaker_count"
                    ]
                ),
                "odds_over_median": float(
                    market[
                        "OVER"
                    ][
                        "median_odds"
                    ]
                ),
                "odds_under_median": float(
                    market[
                        "UNDER"
                    ][
                        "median_odds"
                    ]
                ),
                "market_probability": float(
                    market_probability
                ),
                "m2b_lambda_home": lh,
                "m2b_lambda_away": la,
                "m2b_total_probability": float(
                    m2b_probability
                ),
                "snapshot_id": (
                    snapshot.pk
                ),
                "captured_at": (
                    snapshot.captured_at
                    .isoformat()
                    if snapshot.captured_at
                    else None
                ),
                "source_updated_at": (
                    snapshot.source_updated_at
                    .isoformat()
                    if snapshot.source_updated_at
                    else None
                ),
                "hours_to_kickoff": float(
                    (
                        snapshot.kickoff
                        - now
                    ).total_seconds()
                    / 3600.0
                ),
            }

            new_rows.append(
                row
            )

    if not new_rows:
        return {
            "snapshots_scanned": len(
                snapshots
            ),
            "matches_scored": 0,
            "new_candidates": 0,
            "history_n": history_n,
            "reasons": dict(reasons),
        }

    probabilities = (
        m14.predict_proba(
            new_rows
        )
    )

    corrections = (
        m14.correction(
            new_rows
        )
    )

    for row, p, correction in zip(
        new_rows,
        probabilities,
        corrections,
    ):
        row[
            "m14_probability"
        ] = float(p)

        row[
            "m14_logit_correction"
        ] = float(correction)

        row[
            "market_ev"
        ] = float(
            row[
                "market_probability"
            ]
            * row[
                "median_odds"
            ]
            - 1.0
        )

        row[
            "m2b_ev"
        ] = float(
            row[
                "m2b_total_probability"
            ]
            * row[
                "median_odds"
            ]
            - 1.0
        )

        row[
            "m14_ev"
        ] = float(
            row[
                "m14_probability"
            ]
            * row[
                "median_odds"
            ]
            - 1.0
        )

    new_rows.sort(
        key=lambda row: (
            row["kickoff"],
            row["match_id"],
            0
            if row["outcome"]
            == "OVER"
            else 1,
        )
    )

    append_jsonl(
        CANDIDATES_PATH,
        new_rows,
    )

    finalize_completed_days(
        now
    )

    write_current_status(
        now
    )

    return {
        "snapshots_scanned": len(
            snapshots
        ),
        "matches_scored": len(
            {
                row["match_id"]
                for row in new_rows
            }
        ),
        "new_candidates": len(
            new_rows
        ),
        "history_n": history_n,
        "reasons": dict(reasons),
    }


def settle():
    # ORM is needed only for actual settlement, not for pure unit tests.
    from football.models import Match

    candidates = read_jsonl(
        CANDIDATES_PATH
    )

    settlements = read_jsonl(
        SETTLEMENTS_PATH
    )

    settled_keys = {
        _candidate_key(row)
        for row in settlements
    }

    pending = [
        row
        for row in candidates
        if _candidate_key(row)
        not in settled_keys
    ]

    if not pending:
        return {
            "new_settlements": 0,
            "pending": 0,
        }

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

        actual = total_result(
            match["home_score"],
            match["away_score"],
            LINE,
        )

        hit = int(
            actual
            == row["outcome"]
        )

        frozen_odds = float(
            row["median_odds"]
        )

        new_rows.append(
            {
                "schema_version": 1,
                "experiment": (
                    "m14_25_selective_shadow_v1"
                ),
                "match_id": int(
                    row["match_id"]
                ),
                "outcome": (
                    row["outcome"]
                ),
                "line": LINE,
                "settled_at": (
                    now.isoformat()
                ),
                "home_goals": int(
                    match[
                        "home_score"
                    ]
                ),
                "away_goals": int(
                    match[
                        "away_score"
                    ]
                ),
                "actual": actual,
                "hit": hit,
                "frozen_odds": (
                    frozen_odds
                ),
                "profit_units": (
                    frozen_odds - 1.0
                    if hit
                    else -1.0
                ),
            }
        )

    new_rows.sort(
        key=lambda row: (
            row["match_id"],
            0
            if row["outcome"]
            == "OVER"
            else 1,
        )
    )

    append_jsonl(
        SETTLEMENTS_PATH,
        new_rows,
    )

    return {
        "new_settlements": len(
            new_rows
        ),
        "pending": (
            len(pending)
            - len(new_rows)
        ),
    }


def one_per_match(rows, probability_key):
    grouped = defaultdict(list)

    for row in rows:
        grouped[
            int(row["match_id"])
        ].append(row)

    chosen = []

    ev_key = {
        "market_probability": (
            "market_ev"
        ),
        "m2b_total_probability": (
            "m2b_ev"
        ),
        "m14_probability": (
            "m14_ev"
        ),
    }[
        probability_key
    ]

    for match_id in sorted(
        grouped
    ):
        candidates = sorted(
            grouped[match_id],
            key=lambda row: (
                -float(
                    row[
                        probability_key
                    ]
                ),
                -float(
                    row[
                        ev_key
                    ]
                ),
                0
                if row[
                    "outcome"
                ]
                == "OVER"
                else 1,
            ),
        )

        chosen.append(
            candidates[0]
        )

    return chosen


def policy_rows_for_day(
    day_rows,
    model_name,
    probability_key,
):
    one = one_per_match(
        day_rows,
        probability_key,
    )

    ev_key = {
        "MARKET": "market_ev",
        "M2B": "m2b_ev",
        "M14": "m14_ev",
    }[
        model_name
    ]

    ranked = sorted(
        one,
        key=lambda row: (
            -float(
                row[
                    probability_key
                ]
            ),
            -float(
                row[
                    ev_key
                ]
            ),
            int(
                row[
                    "match_id"
                ]
            ),
            0
            if row[
                "outcome"
            ]
            == "OVER"
            else 1,
        ),
    )

    result = []

    for k in TOP_K:
        for rank, row in enumerate(
            ranked[:k],
            start=1,
        ):
            result.append(
                (
                    f"{model_name}_TOP{k}",
                    rank,
                    row,
                )
            )

    p65 = [
        row
        for row in ranked
        if float(
            row[
                probability_key
            ]
        )
        >= P_FLOOR
    ]

    for rank, row in enumerate(
        p65,
        start=1,
    ):
        result.append(
            (
                f"{model_name}_P65",
                rank,
                row,
            )
        )

    return result


def finalize_completed_days(
    now=None,
):
    now = now or timezone.now()

    today = (
        now.astimezone(KYIV)
        .date()
        .isoformat()
    )

    candidates = read_jsonl(
        CANDIDATES_PATH
    )

    finalized = read_jsonl(
        FINALIZED_DAYS_PATH
    )

    done = {
        row["local_date"]
        for row in finalized
    }

    days = sorted(
        {
            row["local_date"]
            for row in candidates
            if row["local_date"]
            < today
            and row["local_date"]
            not in done
        }
    )

    if not days:
        return 0

    existing_selection_keys = {
        _selection_key(row)
        for row in read_jsonl(
            DAILY_SELECTIONS_PATH
        )
    }

    selection_rows = []
    finalized_rows = []

    for day in days:
        day_rows = [
            row
            for row in candidates
            if row[
                "local_date"
            ]
            == day
        ]

        day_policy_counts = {}

        for (
            model_name,
            probability_key,
        ) in MODELS.items():
            policy_rows = (
                policy_rows_for_day(
                    day_rows,
                    model_name,
                    probability_key,
                )
            )

            counts = defaultdict(int)

            for (
                policy,
                rank,
                row,
            ) in policy_rows:
                key = (
                    policy,
                    day,
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                )

                if key in existing_selection_keys:
                    continue

                selected_probability = float(
                    row[
                        probability_key
                    ]
                )

                selection_rows.append(
                    {
                        "schema_version": 1,
                        "experiment": (
                            "m14_25_selective_shadow_v1"
                        ),
                        "policy": policy,
                        "model": model_name,
                        "local_date": day,
                        "finalized_at": (
                            now.isoformat()
                        ),
                        "rank_in_day": rank,
                        "match_id": int(
                            row[
                                "match_id"
                            ]
                        ),
                        "kickoff": (
                            row[
                                "kickoff"
                            ]
                        ),
                        "line": LINE,
                        "outcome": (
                            row[
                                "outcome"
                            ]
                        ),
                        "frozen_odds": float(
                            row[
                                "median_odds"
                            ]
                        ),
                        "probability": (
                            selected_probability
                        ),
                        "predicted_ev": float(
                            selected_probability
                            * row[
                                "median_odds"
                            ]
                            - 1.0
                        ),
                        "market_probability": float(
                            row[
                                "market_probability"
                            ]
                        ),
                        "m2b_total_probability": float(
                            row[
                                "m2b_total_probability"
                            ]
                        ),
                        "m14_probability": float(
                            row[
                                "m14_probability"
                            ]
                        ),
                        "freeze_sha256": (
                            row[
                                "freeze_sha256"
                            ]
                        ),
                    }
                )

                existing_selection_keys.add(
                    key
                )

                counts[
                    policy
                ] += 1

            day_policy_counts.update(
                counts
            )

        finalized_rows.append(
            {
                "schema_version": 1,
                "experiment": (
                    "m14_25_selective_shadow_v1"
                ),
                "local_date": day,
                "finalized_at": (
                    now.isoformat()
                ),
                "candidate_rows": len(
                    day_rows
                ),
                "unique_matches": len(
                    {
                        int(
                            row[
                                "match_id"
                            ]
                        )
                        for row
                        in day_rows
                    }
                ),
                "policy_counts": dict(
                    sorted(
                        day_policy_counts.items()
                    )
                ),
            }
        )

    append_jsonl(
        DAILY_SELECTIONS_PATH,
        selection_rows,
    )

    append_jsonl(
        FINALIZED_DAYS_PATH,
        finalized_rows,
    )

    return len(
        finalized_rows
    )


def live_policy_summary(
    day_rows,
):
    result = {}

    for (
        model_name,
        probability_key,
    ) in MODELS.items():
        one = one_per_match(
            day_rows,
            probability_key,
        )

        ranked = sorted(
            one,
            key=lambda row: (
                -float(
                    row[
                        probability_key
                    ]
                ),
                int(
                    row[
                        "match_id"
                    ]
                ),
            ),
        )

        model_result = {}

        for k in TOP_K:
            picks = ranked[:k]

            model_result[
                f"TOP{k}"
            ] = {
                "count": len(
                    picks
                ),
                "weakest_probability": (
                    min(
                        float(
                            row[
                                probability_key
                            ]
                        )
                        for row in picks
                    )
                    if picks
                    else None
                ),
                "over": sum(
                    row["outcome"]
                    == "OVER"
                    for row in picks
                ),
                "under": sum(
                    row["outcome"]
                    == "UNDER"
                    for row in picks
                ),
            }

        p65 = [
            row
            for row in ranked
            if float(
                row[
                    probability_key
                ]
            )
            >= P_FLOOR
        ]

        model_result[
            "P65"
        ] = {
            "count": len(
                p65
            ),
            "over": sum(
                row[
                    "outcome"
                ]
                == "OVER"
                for row in p65
            ),
            "under": sum(
                row[
                    "outcome"
                ]
                == "UNDER"
                for row in p65
            ),
        }

        result[
            model_name
        ] = model_result

    return result


def write_current_status(
    now=None,
):
    now = now or timezone.now()

    today = (
        now.astimezone(KYIV)
        .date()
        .isoformat()
    )

    candidates = read_jsonl(
        CANDIDATES_PATH
    )

    day_rows = [
        row
        for row in candidates
        if row[
            "local_date"
        ]
        == today
    ]

    status = {
        "experiment": (
            "m14_25_selective_shadow_v1"
        ),
        "local_date": today,
        "status": (
            "LIVE_NOT_FINALIZED"
        ),
        "candidate_rows": len(
            day_rows
        ),
        "unique_matches": len(
            {
                int(
                    row[
                        "match_id"
                    ]
                )
                for row in day_rows
            }
        ),
        "over_candidates": sum(
            row["outcome"]
            == "OVER"
            for row in day_rows
        ),
        "under_candidates": sum(
            row["outcome"]
            == "UNDER"
            for row in day_rows
        ),
        "policies": (
            live_policy_summary(
                day_rows
            )
        ),
        "updated_at": (
            now.isoformat()
        ),
    }

    atomic_json(
        CURRENT_STATUS_PATH,
        status,
    )

    return status


def _safe_metrics(
    rows,
    probability_key,
):
    if not rows:
        return None

    try:
        return probability_metrics(
            rows,
            [
                row[
                    probability_key
                ]
                for row in rows
            ],
        )
    except Exception:
        y = np.asarray(
            [
                row[
                    "hit"
                ]
                for row in rows
            ],
            dtype=float,
        )

        p = np.asarray(
            [
                row[
                    probability_key
                ]
                for row in rows
            ],
            dtype=float,
        )

        p = np.clip(
            p,
            1e-6,
            1.0 - 1e-6,
        )

        return {
            "n": len(rows),
            "actual_hit_rate": float(
                np.mean(y)
            ),
            "mean_predicted_probability": float(
                np.mean(p)
            ),
            "calibration_gap": float(
                np.mean(y)
                - np.mean(p)
            ),
            "logloss": float(
                -np.mean(
                    y * np.log(p)
                    + (
                        1.0 - y
                    )
                    * np.log(
                        1.0 - p
                    )
                )
            ),
            "brier": float(
                np.mean(
                    (
                        p - y
                    ) ** 2
                )
            ),
            "roc_auc": None,
        }


def _policy_stats(
    selections,
    settlements_by_key,
):
    settled = []

    for row in selections:
        settlement = (
            settlements_by_key.get(
                (
                    int(
                        row[
                            "match_id"
                        ]
                    ),
                    row[
                        "outcome"
                    ],
                )
            )
        )

        if settlement is None:
            continue

        merged = dict(
            row
        )

        merged[
            "hit"
        ] = int(
            settlement["hit"]
        )

        merged[
            "profit_units"
        ] = float(
            settlement[
                "profit_units"
            ]
        )

        settled.append(
            merged
        )

    if not settled:
        return {
            "selected": len(
                selections
            ),
            "settled": 0,
            "pending": len(
                selections
            ),
            "accuracy": None,
            "mean_probability": None,
            "calibration_gap": None,
            "logloss": None,
            "brier": None,
            "average_odds": None,
            "profit_units": 0.0,
            "roi": None,
        }

    y = np.asarray(
        [
            row["hit"]
            for row in settled
        ],
        dtype=float,
    )

    p = np.asarray(
        [
            row[
                "probability"
            ]
            for row in settled
        ],
        dtype=float,
    )

    p = np.clip(
        p,
        1e-6,
        1.0 - 1e-6,
    )

    profit = float(
        sum(
            row[
                "profit_units"
            ]
            for row in settled
        )
    )

    return {
        "selected": len(
            selections
        ),
        "settled": len(
            settled
        ),
        "pending": (
            len(selections)
            - len(settled)
        ),
        "accuracy": float(
            np.mean(y)
        ),
        "mean_probability": float(
            np.mean(p)
        ),
        "calibration_gap": float(
            np.mean(y)
            - np.mean(p)
        ),
        "logloss": float(
            -np.mean(
                y * np.log(p)
                + (
                    1.0 - y
                )
                * np.log(
                    1.0 - p
                )
            )
        ),
        "brier": float(
            np.mean(
                (
                    p - y
                ) ** 2
            )
        ),
        "average_odds": float(
            np.mean(
                [
                    row[
                        "frozen_odds"
                    ]
                    for row in settled
                ]
            )
        ),
        "profit_units": (
            profit
        ),
        "roi": float(
            profit
            / len(settled)
        ),
    }


def _checkpoint(
    n,
):
    for checkpoint in CHECKPOINTS:
        if n < checkpoint:
            return {
                "current": n,
                "next": checkpoint,
                "progress": float(
                    n
                    / checkpoint
                ),
                "status": (
                    "INSUFFICIENT_PROSPECTIVE_SAMPLE"
                    if n < 50
                    else "CHECKPOINT_IN_PROGRESS"
                ),
            }

    return {
        "current": n,
        "next": None,
        "progress": 1.0,
        "status": (
            "MAX_CHECKPOINT_REACHED"
        ),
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
        DAILY_SELECTIONS_PATH
    )

    finalized_days = read_jsonl(
        FINALIZED_DAYS_PATH
    )

    settlements_by_key = {
        _candidate_key(row): row
        for row in settlements
    }

    settled_candidate_rows = []

    candidate_by_key = {
        _candidate_key(row): row
        for row in candidates
    }

    for key, settlement in (
        settlements_by_key.items()
    ):
        candidate = candidate_by_key.get(
            key
        )

        if candidate is None:
            continue

        row = dict(candidate)
        row["hit"] = int(
            settlement["hit"]
        )

        settled_candidate_rows.append(
            row
        )

    scorer_quality = {}

    for (
        model_name,
        probability_key,
    ) in MODELS.items():
        scorer_quality[
            model_name
        ] = _safe_metrics(
            settled_candidate_rows,
            probability_key,
        )

    policy_names = []

    for model in MODELS:
        policy_names.extend(
            [
                f"{model}_TOP10",
                f"{model}_TOP20",
                f"{model}_P65",
            ]
        )

    policy_report = {}

    for policy in policy_names:
        rows = [
            row
            for row in selections
            if row[
                "policy"
            ]
            == policy
        ]

        stats = _policy_stats(
            rows,
            settlements_by_key,
        )

        stats[
            "checkpoint"
        ] = _checkpoint(
            stats[
                "settled"
            ]
        )

        policy_report[
            policy
        ] = stats

    report = {
        "experiment": (
            "m14_25_selective_shadow_v1"
        ),
        "freeze_sha256": (
            freeze_hash
        ),
        "freeze_created_at": (
            freeze[
                "created_at"
            ]
        ),
        "warning": (
            freeze[
                "warning"
            ]
        ),
        "counts": {
            "candidate_rows": len(
                candidates
            ),
            "candidate_matches": len(
                {
                    int(
                        row[
                            "match_id"
                        ]
                    )
                    for row in candidates
                }
            ),
            "settlements": len(
                settlements
            ),
            "pending_candidates": (
                len(candidates)
                - len(settlements)
            ),
            "finalized_days": len(
                finalized_days
            ),
            "daily_selection_rows": len(
                selections
            ),
        },
        "scorer_quality": (
            scorer_quality
        ),
        "policies": (
            policy_report
        ),
        "current_day": (
            read_json(
                CURRENT_STATUS_PATH
            )
            if CURRENT_STATUS_PATH.is_file()
            else None
        ),
    }

    return report


def report_text(
    report,
):
    lines = [
        "MAGICSCORE M14_25 PROSPECTIVE SHADOW v1",
        "POST-HOC SELECTIVE HYPOTHESIS",
        "",
        f"FREEZE: {report['freeze_created_at']}",
        f"SHA256: {report['freeze_sha256']}",
        "",
        "COUNTS",
        (
            f"Candidates: "
            f"{report['counts']['candidate_rows']} "
            f"rows / "
            f"{report['counts']['candidate_matches']} "
            f"matches"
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
        "SCORER QUALITY",
        "MODEL      N      HIT   MEAN_P      CAL       LL    BRIER     AUC",
    ]

    for model in (
        "MARKET",
        "M2B",
        "M14",
    ):
        item = report[
            "scorer_quality"
        ][model]

        if item is None:
            lines.append(
                f"{model:<8} no settled rows"
            )
            continue

        auc = (
            f"{item['roc_auc']:.4f}"
            if item.get(
                "roc_auc"
            ) is not None
            else "n/a"
        )

        lines.append(
            f"{model:<8} "
            f"{item['n']:6d} "
            f"{item['actual_hit_rate']:8.4f} "
            f"{item['mean_predicted_probability']:8.4f} "
            f"{item['calibration_gap']:+8.4f} "
            f"{item['logloss']:8.5f} "
            f"{item['brier']:8.5f} "
            f"{auc:>7}"
        )

    lines += [
        "",
        "FROZEN POLICIES",
        (
            "POLICY           SEL SETT PEND "
            "ACC      P       CAL      LL      BR       ODDS     ROI"
        ),
    ]

    for policy in sorted(
        report["policies"]
    ):
        item = report[
            "policies"
        ][policy]

        def fmt(value, digits=4):
            if value is None:
                return "n/a"
            return f"{value:.{digits}f}"

        lines.append(
            f"{policy:<16} "
            f"{item['selected']:4d} "
            f"{item['settled']:4d} "
            f"{item['pending']:4d} "
            f"{fmt(item['accuracy']):>7} "
            f"{fmt(item['mean_probability']):>7} "
            f"{fmt(item['calibration_gap']):>8} "
            f"{fmt(item['logloss'],5):>8} "
            f"{fmt(item['brier'],5):>8} "
            f"{fmt(item['average_odds'],3):>8} "
            f"{fmt(item['roi']):>7}"
        )

        checkpoint = item[
            "checkpoint"
        ]

        lines.append(
            "  checkpoint: "
            f"{checkpoint['current']}/"
            f"{checkpoint['next'] or 'done'} "
            f"{checkpoint['status']}"
        )

    current = report.get(
        "current_day"
    )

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
        ]

        for model in (
            "MARKET",
            "M2B",
            "M14",
        ):
            p = current[
                "policies"
            ][model]

            lines.append(
                f"{model}: "
                f"TOP10={p['TOP10']['count']} "
                f"TOP20={p['TOP20']['count']} "
                f"P65={p['P65']['count']}"
            )

    return "\n".join(
        lines
    ) + "\n"


def write_report():
    now = timezone.now()

    finalize_completed_days(
        now
    )

    write_current_status(
        now
    )

    report = build_report()

    atomic_json(
        REPORT_JSON_PATH,
        report,
    )

    REPORT_TXT_PATH.write_text(
        report_text(
            report
        ),
        encoding="utf-8",
    )

    return report
