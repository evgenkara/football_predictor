"""Deterministic, pre-match-only cutoff resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from .domain import (
    CanonicalMarket,
    Cutoff,
    IdentityClass,
    ResolutionStatus,
    SnapshotResolution,
)


CUTOFF_SECONDS = {
    Cutoff.T24: 24 * 3600,
    Cutoff.T12: 12 * 3600,
    Cutoff.T6: 6 * 3600,
    Cutoff.T3: 3 * 3600,
    Cutoff.T1: 3600,
    Cutoff.CLOSE: 0,
}


@dataclass(frozen=True)
class CutoffPolicy:
    """Maximum distance still classified as good, in seconds.

    Target cutoffs never look forward: a T6 query may use a capture at T6:05
    but never one at T5:55.  CLOSE means the latest strictly pre-kickoff row.
    Staler rows are returned explicitly as STALE rather than silently treated
    as equivalent to the requested cutoff.
    """

    good_tolerance_seconds: dict[Cutoff, int] = field(default_factory=lambda: {
        Cutoff.T24: 6 * 3600,
        Cutoff.T12: 3 * 3600,
        Cutoff.T6: 2 * 3600,
        Cutoff.T3: 3600,
        Cutoff.T1: 30 * 60,
        Cutoff.CLOSE: 60 * 60,
    })


DEFAULT_CUTOFF_POLICY = CutoffPolicy()


def _missing(cutoff: Cutoff, status: ResolutionStatus, reason: str) -> SnapshotResolution:
    return SnapshotResolution(
        requested_cutoff=cutoff,
        status=status,
        market=None,
        selected_captured_at=None,
        actual_seconds_to_kickoff=None,
        age_from_target_seconds=None,
        provider=None,
        completeness=0.0,
        reason=reason,
    )


def resolve_snapshot(
    candidates: list[CanonicalMarket] | tuple[CanonicalMarket, ...],
    cutoff: Cutoff,
    *,
    policy: CutoffPolicy = DEFAULT_CUTOFF_POLICY,
) -> SnapshotResolution:
    cutoff = Cutoff(cutoff)
    if not candidates:
        return _missing(cutoff, ResolutionStatus.MISSING, "no market snapshots")

    safe = []
    ambiguous = False
    invalid = False
    for market in candidates:
        identity = market.identity
        if identity is not None and not identity.is_safe:
            ambiguous = ambiguous or identity.classification in {
                IdentityClass.REVIEW,
                IdentityClass.AMBIGUOUS,
            }
            continue
        if not market.valid:
            invalid = True
            continue
        target_at = market.kickoff_at - timedelta(seconds=CUTOFF_SECONDS[cutoff])
        if market.captured_at >= market.kickoff_at:
            invalid = True
            continue
        if cutoff is not Cutoff.CLOSE and market.captured_at > target_at:
            continue
        safe.append(market)

    if not safe:
        if ambiguous:
            return _missing(cutoff, ResolutionStatus.AMBIGUOUS_IDENTITY, "no safely resolved fixture identity")
        if invalid:
            return _missing(cutoff, ResolutionStatus.INVALID, "only invalid or post-kickoff snapshots")
        return _missing(cutoff, ResolutionStatus.MISSING, "no snapshot at or before cutoff")

    target_seconds = CUTOFF_SECONDS[cutoff]
    selected = min(
        safe,
        key=lambda market: (
            abs((market.kickoff_at - market.captured_at).total_seconds() - target_seconds),
            -market.captured_at.timestamp(),
            market.provider,
            market.bookmaker or "",
        ),
    )
    actual_seconds = (selected.kickoff_at - selected.captured_at).total_seconds()
    age = actual_seconds if cutoff is Cutoff.CLOSE else actual_seconds - target_seconds
    if not selected.complete:
        status = ResolutionStatus.PARTIAL
        reason = "nearest eligible snapshot has an incomplete selection set"
    elif age <= policy.good_tolerance_seconds[cutoff]:
        status = ResolutionStatus.EXACT_OR_GOOD
        reason = "nearest complete snapshot within configured tolerance"
    else:
        status = ResolutionStatus.STALE
        reason = "nearest complete snapshot exceeds configured tolerance"
    return SnapshotResolution(
        requested_cutoff=cutoff,
        status=status,
        market=selected,
        selected_captured_at=selected.captured_at,
        actual_seconds_to_kickoff=actual_seconds,
        age_from_target_seconds=age,
        provider=selected.provider,
        completeness=1.0 if selected.complete else 0.0,
        reason=reason,
    )
