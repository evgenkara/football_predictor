"""Strict, read-only M16D evidence adapter."""

from datetime import datetime
import re

from .unified import ModelEvidence, validate_vector


def timestamp(value):
    if isinstance(value, datetime):
        result = value
    else:
        result = datetime.fromisoformat(
            str(value).replace("Z", "+00:00")
        )

    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("NAIVE_TIMESTAMP")

    return result


def adapt_m16d_candidate(
    row,
    *,
    match_id,
    kickoff,
    snapshot_id,
    snapshot_captured_at,
    trusted_freeze_sha256,
    as_of,
):
    """Convert one frozen M16D candidate into causal evidence."""

    if int(row["match_id"]) != int(match_id):
        raise ValueError("MATCH_ID_MISMATCH")

    if int(row["snapshot_id"]) != int(snapshot_id):
        raise ValueError("SNAPSHOT_ID_MISMATCH")

    if timestamp(row["kickoff"]) != timestamp(kickoff):
        raise ValueError("KICKOFF_MISMATCH")

    frozen_sha = str(row["m16d_freeze_sha256"]).lower()
    trusted_sha = str(trusted_freeze_sha256).lower()

    if (
        not re.fullmatch(r"[0-9a-f]{64}", trusted_sha)
        or frozen_sha != trusted_sha
    ):
        raise ValueError("FREEZE_MISMATCH")

    captured = timestamp(row["captured_at"])
    stored_capture = timestamp(snapshot_captured_at)

    if captured != stored_capture:
        raise ValueError("CAPTURE_TIMESTAMP_MISMATCH")

    source_updated = (
        timestamp(row["source_updated_at"])
        if row.get("source_updated_at")
        else captured
    )

    scoring = timestamp(row["scoring_time"])

    # Do not mistake an earlier scoring timestamp for
    # proof that the candidate was already committed.
    published = max(
        timestamp(row["candidate_created_at"]),
        timestamp(row["frozen_at"]),
    )

    available = max(captured, source_updated)

    if not (
        available <= scoring <= published
        <= timestamp(as_of) < timestamp(kickoff)
    ):
        raise ValueError("NON_CAUSAL_TIMELINE")

    vector = validate_vector(
        "OU25",
        (
            ("OVER", row["m16d_over_25"]),
            ("UNDER", row["m16d_under_25"]),
        ),
    )

    return ModelEvidence(
        match_id=int(match_id),
        kickoff=timestamp(kickoff),
        market="OU25",
        model_name="M16D",
        freeze_sha256=trusted_sha,
        source_snapshot_id=str(snapshot_id),
        input_available_at=available,
        scored_at=scoring,
        published_at=published,
        probabilities=vector,
    )
