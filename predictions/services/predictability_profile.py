from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping

from predictions.services.evidence_registry import (
    EvidencePermissions,
    ScientificStatus,
)


class MarketFamily(StrEnum):
    ONE_X_TWO = "1X2"
    TOTALS = "TOTALS"
    BTTS = "BTTS"
    GOAL_MARKETS = "GOAL_MARKETS"


class AvailabilityState(StrEnum):
    AVAILABLE = "AVAILABLE"
    MISSING = "MISSING"
    NOT_APPLICABLE = "NOT_APPLICABLE"
    UNMATURED = "UNMATURED"
    FORBIDDEN = "FORBIDDEN"


class SignalDirection(StrEnum):
    LOWER_IS_SAFER = "LOWER_IS_SAFER"
    HIGHER_IS_SAFER = "HIGHER_IS_SAFER"
    NEUTRAL = "NEUTRAL"


class DecisionDisposition(StrEnum):
    RESEARCH_ONLY = "RESEARCH_ONLY"
    NO_PICK = "NO_PICK"
    WATCHLIST = "WATCHLIST"
    PUBLISH_CANDIDATE = (
        "PUBLISH_CANDIDATE"
    )


def _probability(
    name: str,
    value: float | None,
) -> None:
    if value is None:
        return

    if not (
        0.0
        <= float(value)
        <= 1.0
    ):
        raise ValueError(
            f"{name} must be in [0, 1]"
        )


@dataclass(
    frozen=True,
    slots=True,
)
class ModelState:
    selected_probability: float | None
    confidence: float | None

    margin: float | None = None
    decisiveness: float | None = None

    def validate(self) -> None:
        _probability(
            "selected_probability",
            self.selected_probability,
        )

        _probability(
            "confidence",
            self.confidence,
        )

        _probability(
            "decisiveness",
            self.decisiveness,
        )

    def to_dict(self) -> dict:
        return {
            "selected_probability":
                self.selected_probability,
            "confidence":
                self.confidence,
            "margin":
                self.margin,
            "decisiveness":
                self.decisiveness,
        }


@dataclass(
    frozen=True,
    slots=True,
)
class MarketState:
    odds: float | None
    implied_probability: float | None = None
    bookmaker_count: int | None = None

    snapshot_id: int | None = None
    captured_at: str | None = None

    def validate(self) -> None:
        if (
            self.odds is not None
            and float(
                self.odds
            ) <= 1.0
        ):
            raise ValueError(
                "odds must be > 1.0"
            )

        _probability(
            "implied_probability",
            self.implied_probability,
        )

        if (
            self.bookmaker_count
            is not None
            and self.bookmaker_count < 0
        ):
            raise ValueError(
                "bookmaker_count must be >= 0"
            )

    def to_dict(self) -> dict:
        return {
            "odds":
                self.odds,
            "implied_probability":
                self.implied_probability,
            "bookmaker_count":
                self.bookmaker_count,
            "snapshot_id":
                self.snapshot_id,
            "captured_at":
                self.captured_at,
        }


@dataclass(
    frozen=True,
    slots=True,
)
class SignalState:
    name: str
    availability: AvailabilityState

    value: float | None = None

    direction: SignalDirection = (
        SignalDirection.NEUTRAL
    )

    source_experiment: str | None = None
    observed_at: str | None = None

    reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "name":
                self.name,
            "availability":
                self.availability.value,
            "value":
                self.value,
            "direction":
                self.direction.value,
            "source_experiment":
                self.source_experiment,
            "observed_at":
                self.observed_at,
            "reason":
                self.reason,
        }


@dataclass(
    frozen=True,
    slots=True,
)
class EvidenceState:
    experiment_id: str

    maturity: ScientificStatus
    availability: AvailabilityState

    permissions: EvidencePermissions

    observed_at: str | None = None
    candidate_created_at: str | None = None

    reason: str | None = None

    values: Mapping[
        str,
        Any,
    ] = field(
        default_factory=dict
    )

    def to_dict(self) -> dict:
        return {
            "experiment_id":
                self.experiment_id,

            "maturity":
                self.maturity.value,

            "availability":
                self.availability.value,

            "permissions": {
                "research_analysis":
                    self.permissions.research_analysis,

                "prospective_shadow":
                    self.permissions.prospective_shadow,

                "selector_screening":
                    self.permissions.selector_screening,

                "confirmatory_validation":
                    self.permissions.confirmatory_validation,

                "publication_veto":
                    self.permissions.publication_veto,

                "product_router":
                    self.permissions.product_router,

                "product_publish":
                    self.permissions.product_publish,
            },

            "observed_at":
                self.observed_at,

            "candidate_created_at":
                self.candidate_created_at,

            "reason":
                self.reason,

            "values":
                dict(
                    self.values
                ),
        }


@dataclass(
    frozen=True,
    slots=True,
)
class DataQualityState:
    freshness_ok: bool | None = None
    market_depth_ok: bool | None = None
    integrity_ok: bool | None = None

    missing_fields: tuple[
        str,
        ...,
    ] = ()

    warnings: tuple[
        str,
        ...,
    ] = ()

    def to_dict(self) -> dict:
        return {
            "freshness_ok":
                self.freshness_ok,

            "market_depth_ok":
                self.market_depth_ok,

            "integrity_ok":
                self.integrity_ok,

            "missing_fields":
                list(
                    self.missing_fields
                ),

            "warnings":
                list(
                    self.warnings
                ),
        }


@dataclass(
    frozen=True,
    slots=True,
)
class DecisionTrace:
    disposition: DecisionDisposition

    reasons: tuple[
        str,
        ...,
    ] = ()

    blocks: tuple[
        str,
        ...,
    ] = ()

    warnings: tuple[
        str,
        ...,
    ] = ()

    def to_dict(self) -> dict:
        return {
            "disposition":
                self.disposition.value,

            "reasons":
                list(
                    self.reasons
                ),

            "blocks":
                list(
                    self.blocks
                ),

            "warnings":
                list(
                    self.warnings
                ),
        }


@dataclass(
    frozen=True,
    slots=True,
)
class PredictabilityProfile:
    """
    Typed read-only contract for future Predictability Core.

    Deliberately contains NO aggregate "predictability score".
    v0 stores facts, evidence, permissions and decision trace.
    """

    match_id: int
    market: MarketFamily
    pick: str
    decision_at: str

    model: ModelState
    market_state: MarketState

    signals: tuple[
        SignalState,
        ...,
    ] = ()

    evidence: tuple[
        EvidenceState,
        ...,
    ] = ()

    data_quality: DataQualityState = field(
        default_factory=DataQualityState
    )

    trace: DecisionTrace = field(
        default_factory=lambda: DecisionTrace(
            disposition=(
                DecisionDisposition.RESEARCH_ONLY
            ),
            reasons=(
                "PredictabilityProfile v0 "
                "is read-only research state.",
            ),
        )
    )

    def validate(self) -> None:
        if self.match_id <= 0:
            raise ValueError(
                "match_id must be positive"
            )

        if not self.pick:
            raise ValueError(
                "pick is required"
            )

        if not self.decision_at:
            raise ValueError(
                "decision_at is required"
            )

        self.model.validate()
        self.market_state.validate()

        signal_names = [
            item.name
            for item in self.signals
        ]

        if (
            len(signal_names)
            != len(
                set(
                    signal_names
                )
            )
        ):
            raise ValueError(
                "duplicate signal names"
            )

        evidence_ids = [
            item.experiment_id
            for item in self.evidence
        ]

        if (
            len(evidence_ids)
            != len(
                set(
                    evidence_ids
                )
            )
        ):
            raise ValueError(
                "duplicate evidence experiment_id"
            )

    def product_permissions(
        self,
    ) -> dict[str, bool]:
        return {
            item.experiment_id:
                item.permissions.product_enabled()
            for item in self.evidence
        }

    def to_dict(self) -> dict:
        self.validate()

        return {
            "schema_version":
                "predictability_profile_v0",

            "match_id":
                self.match_id,

            "market":
                self.market.value,

            "pick":
                self.pick,

            "decision_at":
                self.decision_at,

            "model":
                self.model.to_dict(),

            "market_state":
                self.market_state.to_dict(),

            "signals": [
                item.to_dict()
                for item in self.signals
            ],

            "evidence": [
                item.to_dict()
                for item in self.evidence
            ],

            "data_quality":
                self.data_quality.to_dict(),

            "trace":
                self.trace.to_dict(),
        }
