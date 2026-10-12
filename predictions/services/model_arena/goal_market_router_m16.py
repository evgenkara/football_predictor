"""M16 Goal Market Router v1.

Research-only deterministic selector over frozen upstream goal-market
signals.

M16 does not generate probabilities itself and does not fit a model.

The first prospective universe is intentionally restricted to:
- frozen M14 O/U 2.5
- frozen M13U BTTS

O/U 1.5 and O/U 3.5 remain retrospective/research-only until they
receive their own clean prospective freeze.

The router is pure:
- no ORM
- no filesystem I/O
- no current-time dependency
- no artifact mutation

NO PICK is a first-class valid result.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from typing import Any


EXPERIMENT = "m16_goal_market_router_v1"

M14_SOURCE_EXPERIMENT = "m14_25_selective_shadow_v1"
M13U_SOURCE_EXPERIMENT = "m13u_btts_shadow_v1"

SUPPORTED_MARKETS = frozenset(
    {
        ("TOTALS_25", "OVER"),
        ("TOTALS_25", "UNDER"),
        ("BTTS", "YES"),
        ("BTTS", "NO"),
    }
)

EV_TOLERANCE = 1e-10

REQUIRED_FIELDS = (
    "match_id",
    "kickoff",
    "market",
    "outcome",
    "probability",
    "market_probability",
    "odds",
    "predicted_ev",
    "source_experiment",
    "source_freeze_sha256",
)


class CandidateValidationError(ValueError):
    """Raised when an M16 canonical candidate violates its contract."""


def _finite_float(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise CandidateValidationError(
            f"{field} must be a finite number"
        )

    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise CandidateValidationError(
            f"{field} must be a finite number"
        ) from exc

    if not math.isfinite(result):
        raise CandidateValidationError(
            f"{field} must be finite"
        )

    return result


def _positive_match_id(value: Any) -> int:
    if isinstance(value, bool):
        raise CandidateValidationError(
            "match_id must be a positive integer"
        )

    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise CandidateValidationError(
            "match_id must be a positive integer"
        ) from exc

    if result <= 0:
        raise CandidateValidationError(
            "match_id must be a positive integer"
        )

    if isinstance(value, float) and value != result:
        raise CandidateValidationError(
            "match_id must be a positive integer"
        )

    return result


def validate_candidate(
    candidate: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and normalize one canonical M16 candidate.

    The input is never mutated.
    """

    if not isinstance(candidate, Mapping):
        raise CandidateValidationError(
            "candidate must be a mapping"
        )

    missing = [
        field
        for field in REQUIRED_FIELDS
        if field not in candidate
    ]

    if missing:
        raise CandidateValidationError(
            "missing candidate fields: "
            + ", ".join(missing)
        )

    match_id = _positive_match_id(
        candidate["match_id"]
    )

    kickoff = candidate["kickoff"]

    if kickoff is None:
        raise CandidateValidationError(
            "kickoff must be present"
        )

    if isinstance(kickoff, str) and not kickoff.strip():
        raise CandidateValidationError(
            "kickoff must be non-empty"
        )

    market = str(candidate["market"]).strip()
    outcome = str(candidate["outcome"]).strip()

    if (market, outcome) not in SUPPORTED_MARKETS:
        raise CandidateValidationError(
            "unsupported M16 market/outcome: "
            f"{market}/{outcome}"
        )

    probability = _finite_float(
        candidate["probability"],
        "probability",
    )

    market_probability = _finite_float(
        candidate["market_probability"],
        "market_probability",
    )

    odds = _finite_float(
        candidate["odds"],
        "odds",
    )

    predicted_ev = _finite_float(
        candidate["predicted_ev"],
        "predicted_ev",
    )

    if not 0.0 <= probability <= 1.0:
        raise CandidateValidationError(
            "probability must be in [0, 1]"
        )

    if not 0.0 <= market_probability <= 1.0:
        raise CandidateValidationError(
            "market_probability must be in [0, 1]"
        )

    if odds <= 1.0:
        raise CandidateValidationError(
            "odds must be > 1"
        )

    expected_ev = probability * odds - 1.0

    if abs(predicted_ev - expected_ev) > EV_TOLERANCE:
        raise CandidateValidationError(
            "predicted_ev mismatch: "
            f"stored={predicted_ev!r}, "
            f"expected={expected_ev!r}"
        )

    source_experiment = str(
        candidate["source_experiment"]
    ).strip()

    source_freeze_sha256 = str(
        candidate["source_freeze_sha256"]
    ).strip()

    if not source_experiment:
        raise CandidateValidationError(
            "source_experiment must be non-empty"
        )

    if not source_freeze_sha256:
        raise CandidateValidationError(
            "source_freeze_sha256 must be non-empty"
        )

    result = dict(candidate)

    result.update(
        {
            "match_id": match_id,
            "market": market,
            "outcome": outcome,
            "probability": probability,
            "market_probability": market_probability,
            "odds": odds,
            "predicted_ev": predicted_ev,
            "source_experiment": source_experiment,
            "source_freeze_sha256": (
                source_freeze_sha256
            ),
        }
    )

    return result


def candidate_edge(
    candidate: Mapping[str, Any],
) -> float:
    row = validate_candidate(candidate)

    return (
        row["probability"]
        - row["market_probability"]
    )


def candidate_rank_key(
    candidate: Mapping[str, Any],
) -> tuple[Any, ...]:
    """Return deterministic best-first ranking key.

    Ranking:
    1. predicted EV descending
    2. model probability descending
    3. model-vs-market edge descending
    4. market lexical order
    5. outcome lexical order
    6. source experiment lexical order
    """

    row = validate_candidate(candidate)

    edge = (
        row["probability"]
        - row["market_probability"]
    )

    return (
        -row["predicted_ev"],
        -row["probability"],
        -edge,
        row["market"],
        row["outcome"],
        row["source_experiment"],
    )


def _validate_policy(
    *,
    min_odds: float,
    max_odds: float,
    min_probability: float | None,
    min_predicted_ev: float,
) -> tuple[float, float, float | None, float]:
    min_odds = _finite_float(
        min_odds,
        "min_odds",
    )
    max_odds = _finite_float(
        max_odds,
        "max_odds",
    )
    min_predicted_ev = _finite_float(
        min_predicted_ev,
        "min_predicted_ev",
    )

    if min_odds <= 1.0:
        raise ValueError(
            "min_odds must be > 1"
        )

    if max_odds <= min_odds:
        raise ValueError(
            "max_odds must be greater than min_odds"
        )

    normalized_probability = None

    if min_probability is not None:
        normalized_probability = _finite_float(
            min_probability,
            "min_probability",
        )

        if not 0.0 <= normalized_probability <= 1.0:
            raise ValueError(
                "min_probability must be in [0, 1]"
            )

    return (
        min_odds,
        max_odds,
        normalized_probability,
        min_predicted_ev,
    )


def eligible_candidates(
    candidates: Iterable[Mapping[str, Any]],
    *,
    min_odds: float = 1.40,
    max_odds: float = 2.50,
    min_probability: float | None = None,
    min_predicted_ev: float = 0.0,
) -> list[dict[str, Any]]:
    """Return validated candidates passing frozen-style gates.

    max_odds is exclusive.
    """

    (
        min_odds,
        max_odds,
        min_probability,
        min_predicted_ev,
    ) = _validate_policy(
        min_odds=min_odds,
        max_odds=max_odds,
        min_probability=min_probability,
        min_predicted_ev=min_predicted_ev,
    )

    result: list[dict[str, Any]] = []

    for candidate in candidates:
        row = validate_candidate(candidate)

        if not (
            min_odds
            <= row["odds"]
            < max_odds
        ):
            continue

        if (
            min_probability is not None
            and row["probability"]
            < min_probability
        ):
            continue

        if (
            row["predicted_ev"]
            < min_predicted_ev
        ):
            continue

        result.append(row)

    return result


def route_match(
    candidates: Iterable[Mapping[str, Any]],
    *,
    min_odds: float = 1.40,
    max_odds: float = 2.50,
    min_probability: float | None = None,
    min_predicted_ev: float = 0.0,
) -> dict[str, Any] | None:
    """Choose at most one goal-market candidate for one match.

    Returns None when nothing is eligible.
    """

    rows = [
        validate_candidate(candidate)
        for candidate in candidates
    ]

    if not rows:
        return None

    match_ids = {
        row["match_id"]
        for row in rows
    }

    if len(match_ids) != 1:
        raise ValueError(
            "route_match received multiple match_ids: "
            f"{sorted(match_ids)}"
        )

    eligible = eligible_candidates(
        rows,
        min_odds=min_odds,
        max_odds=max_odds,
        min_probability=min_probability,
        min_predicted_ev=min_predicted_ev,
    )

    if not eligible:
        return None

    return min(
        eligible,
        key=candidate_rank_key,
    )


def adapt_m14_25_candidate(
    source: Mapping[str, Any],
) -> dict[str, Any]:
    """Adapt one frozen M14 O/U2.5 candidate into M16 schema."""

    if not isinstance(source, Mapping):
        raise CandidateValidationError(
            "M14 source candidate must be a mapping"
        )

    try:
        line = float(source["line"])
    except (KeyError, TypeError, ValueError) as exc:
        raise CandidateValidationError(
            "M14 source line missing or invalid"
        ) from exc

    if line != 2.5:
        raise CandidateValidationError(
            "M16 prospective adapter accepts only M14 line 2.5"
        )

    outcome = str(
        source.get("outcome", "")
    ).strip()

    if outcome not in {"OVER", "UNDER"}:
        raise CandidateValidationError(
            "invalid M14 O/U2.5 outcome"
        )

    source_experiment = str(
        source.get(
            "experiment",
            M14_SOURCE_EXPERIMENT,
        )
    ).strip()

    if source_experiment != M14_SOURCE_EXPERIMENT:
        raise CandidateValidationError(
            "unexpected M14 source experiment: "
            f"{source_experiment}"
        )

    try:
        canonical = {
            "match_id": source["match_id"],
            "kickoff": source["kickoff"],
            "market": "TOTALS_25",
            "outcome": outcome,
            "probability": source[
                "m14_probability"
            ],
            "market_probability": source[
                "market_probability"
            ],
            "odds": source["median_odds"],
            "predicted_ev": source["m14_ev"],
            "source_experiment": (
                source_experiment
            ),
            "source_freeze_sha256": source[
                "freeze_sha256"
            ],
            "source_candidate_created_at": (
                source.get(
                    "candidate_created_at"
                )
            ),
            "source_snapshot_id": source.get(
                "snapshot_id"
            ),
        }
    except KeyError as exc:
        raise CandidateValidationError(
            "missing M14 frozen source field: "
            f"{exc.args[0]}"
        ) from exc

    return validate_candidate(canonical)


def adapt_m13u_candidate(
    source: Mapping[str, Any],
) -> dict[str, Any]:
    """Adapt one frozen M13U BTTS candidate into M16 schema."""

    if not isinstance(source, Mapping):
        raise CandidateValidationError(
            "M13U source candidate must be a mapping"
        )

    outcome = str(
        source.get("outcome", "")
    ).strip()

    if outcome not in {"YES", "NO"}:
        raise CandidateValidationError(
            "invalid M13U BTTS outcome"
        )

    source_experiment = str(
        source.get(
            "experiment",
            M13U_SOURCE_EXPERIMENT,
        )
    ).strip()

    if source_experiment != M13U_SOURCE_EXPERIMENT:
        raise CandidateValidationError(
            "unexpected M13U source experiment: "
            f"{source_experiment}"
        )

    try:
        canonical = {
            "match_id": source["match_id"],
            "kickoff": source["kickoff"],
            "market": "BTTS",
            "outcome": outcome,
            "probability": source[
                "m13u_probability"
            ],
            "market_probability": source[
                "market_probability"
            ],
            "odds": source["median_odds"],
            "predicted_ev": source[
                "predicted_ev"
            ],
            "source_experiment": (
                source_experiment
            ),
            "source_freeze_sha256": source[
                "m13_freeze_sha256"
            ],
            "source_candidate_created_at": (
                source.get(
                    "candidate_created_at"
                )
            ),
            "source_snapshot_id": source.get(
                "snapshot_id"
            ),
        }
    except KeyError as exc:
        raise CandidateValidationError(
            "missing M13U frozen source field: "
            f"{exc.args[0]}"
        ) from exc

    return validate_candidate(canonical)
