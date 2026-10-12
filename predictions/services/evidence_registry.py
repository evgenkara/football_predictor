from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path
from typing import Iterable


class ScientificStatus(StrEnum):
    UNTESTED = "UNTESTED"
    RETROSPECTIVE_SIGNAL = "RETROSPECTIVE_SIGNAL"
    FROZEN_PROSPECTIVE = "FROZEN_PROSPECTIVE"
    PROSPECTIVE_SCREENING = "PROSPECTIVE_SCREENING"
    PROMISING = "PROMISING"
    CONFIRMATORY = "CONFIRMATORY"
    CONFIRMED = "CONFIRMED"
    PRODUCT_ELIGIBLE = "PRODUCT_ELIGIBLE"
    REJECTED = "REJECTED"


class EvidenceRole(StrEnum):
    STRUCTURAL_RISK = "STRUCTURAL_RISK"
    TEMPORAL_RISK = "TEMPORAL_RISK"
    GOAL_DISTRIBUTION = "GOAL_DISTRIBUTION"
    MODEL_DECISIVENESS = "MODEL_DECISIVENESS"
    MARKET_ROUTER = "MARKET_ROUTER"
    SELECTOR_SCREENING = "SELECTOR_SCREENING"
    PREDICTABILITY_ROUTER = "PREDICTABILITY_ROUTER"


class MarketScope(StrEnum):
    ONE_X_TWO = "1X2"
    TOTALS = "TOTALS"
    BTTS = "BTTS"
    GOAL_MARKETS = "GOAL_MARKETS"


@dataclass(
    frozen=True,
    slots=True,
)
class EvidencePermissions:
    research_analysis: bool = True
    prospective_shadow: bool = False
    selector_screening: bool = False
    confirmatory_validation: bool = False

    publication_veto: bool = False
    product_router: bool = False
    product_publish: bool = False

    def product_enabled(self) -> bool:
        return any(
            (
                self.publication_veto,
                self.product_router,
                self.product_publish,
            )
        )


@dataclass(
    frozen=True,
    slots=True,
)
class EvidenceRegistration:
    experiment_id: str
    display_name: str

    market: MarketScope
    role: EvidenceRole

    scientific_status: ScientificStatus
    permissions: EvidencePermissions

    artifact_dir: str
    freeze_file: str
    candidate_file: str | None
    settlement_file: str | None

    dependencies: tuple[str, ...] = ()
    checkpoints: tuple[int, ...] = ()

    # Explicit identity keys for this experiment's own
    # frozen contract. Dependency hashes must never become
    # the experiment identity accidentally.
    contract_hash_keys: tuple[str, ...] = ()

    notes: str = ""


@dataclass(
    frozen=True,
    slots=True,
)
class EvidenceRuntimeState:
    experiment_id: str

    scientific_status: ScientificStatus
    permissions: EvidencePermissions

    artifact_available: bool
    freeze_available: bool

    frozen_at: str | None
    source_commit: str | None

    contract_hash: str | None
    contract_hash_origin: str | None

    candidate_n: int | None
    settlement_n: int | None

    checkpoints: tuple[int, ...]
    next_checkpoint: int | None

    dependencies: tuple[str, ...]

    def to_dict(self) -> dict:
        value = asdict(self)

        value[
            "scientific_status"
        ] = self.scientific_status.value

        return value


REGISTRATIONS: tuple[
    EvidenceRegistration,
    ...,
] = (
    EvidenceRegistration(
        experiment_id="M16G",
        display_name=(
            "1X2 Structural Fragility"
        ),
        market=MarketScope.ONE_X_TWO,
        role=EvidenceRole.STRUCTURAL_RISK,
        scientific_status=(
            ScientificStatus.FROZEN_PROSPECTIVE
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
            selector_screening=True,
        ),
        artifact_dir=(
            "model_arena/"
            "m16g_1x2_fragility_shadow_v1"
        ),
        freeze_file=(
            "prospective_freeze.json"
        ),
        candidate_file=(
            "prospective_candidates.jsonl"
        ),
        settlement_file=(
            "prospective_settlements.jsonl"
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
            "freeze_sha256",
        ),
        notes=(
            "Allowed in prospective selector "
            "screening only; no product veto."
        ),
    ),

    EvidenceRegistration(
        experiment_id="M16L",
        display_name=(
            "1X2 Temporal Market Movement"
        ),
        market=MarketScope.ONE_X_TWO,
        role=EvidenceRole.TEMPORAL_RISK,
        scientific_status=(
            ScientificStatus.FROZEN_PROSPECTIVE
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
        ),
        artifact_dir=(
            "model_arena/"
            "m16l_temporal_market_movement_shadow_v1"
        ),
        freeze_file=(
            "prospective_freeze.json"
        ),
        candidate_file=(
            "prospective_candidates.jsonl"
        ),
        settlement_file=(
            "prospective_settlements.jsonl"
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
            "freeze_sha256",
        ),
        notes=(
            "Evidence collection only; "
            "not used by Selector Arena v1."
        ),
    ),

    EvidenceRegistration(
        experiment_id="M16D",
        display_name=(
            "Goal Distribution Shadow"
        ),
        market=MarketScope.TOTALS,
        role=EvidenceRole.GOAL_DISTRIBUTION,
        scientific_status=(
            ScientificStatus.FROZEN_PROSPECTIVE
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
        ),
        artifact_dir=(
            "model_arena/"
            "goal_distribution_m16d_shadow_v1"
        ),
        freeze_file=(
            "prospective_freeze.json"
        ),
        candidate_file=(
            "prospective_candidates.jsonl"
        ),
        settlement_file=(
            "prospective_settlements.jsonl"
        ),
        dependencies=(
            "M2B_EXTERNAL",
        ),
        contract_hash_keys=(
            "sha256",
            "m16d_freeze_sha256",
        ),
        notes=(
            "Goal-distribution evidence only."
        ),
    ),

    EvidenceRegistration(
        experiment_id="M17C",
        display_name=(
            "BTTS Model Decisiveness"
        ),
        market=MarketScope.BTTS,
        role=EvidenceRole.MODEL_DECISIVENESS,
        scientific_status=(
            ScientificStatus.FROZEN_PROSPECTIVE
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
        ),
        artifact_dir=(
            "model_arena/"
            "m17c_btts_model_decisiveness_shadow_v1"
        ),
        freeze_file="freeze.json",
        candidate_file=(
            "prospective_candidates.jsonl"
        ),
        settlement_file=(
            "prospective_settlements.jsonl"
        ),
        dependencies=(
            "M13U_EXTERNAL",
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
            "m17c_freeze_sha256",
            "freeze_sha256",
        ),
        notes=(
            "BTTS risk evidence only."
        ),
    ),

    EvidenceRegistration(
        experiment_id="M17D",
        display_name=(
            "Goal Market Router"
        ),
        market=MarketScope.GOAL_MARKETS,
        role=EvidenceRole.MARKET_ROUTER,
        scientific_status=(
            ScientificStatus.FROZEN_PROSPECTIVE
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
            selector_screening=True,
        ),
        artifact_dir=(
            "model_arena/"
            "m17d_goal_market_router_shadow_v1"
        ),
        freeze_file="freeze.json",
        candidate_file=(
            "prospective_candidates.jsonl"
        ),
        settlement_file=(
            "prospective_settlements.jsonl"
        ),
        dependencies=(
            "M16D",
            "M17C",
            "M13U_EXTERNAL",
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
            "m17d_freeze_sha256",
            "freeze_sha256",
        ),
        notes=(
            "Shadow routing research; "
            "product routing forbidden."
        ),
    ),

    EvidenceRegistration(
        experiment_id=(
            "TELEGRAM_SELECTOR_ARENA_V1"
        ),
        display_name=(
            "Telegram M16G Selector Arena v1"
        ),
        market=MarketScope.ONE_X_TWO,
        role=EvidenceRole.SELECTOR_SCREENING,
        scientific_status=(
            ScientificStatus.PROSPECTIVE_SCREENING
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
            selector_screening=True,
        ),
        artifact_dir=(
            "product/"
            "telegram_selector_arena_v1"
        ),
        freeze_file="freeze.json",
        candidate_file="candidates.jsonl",
        settlement_file=(
            "settlements.jsonl"
        ),
        dependencies=(
            "M16G",
            "TELEGRAM_QUALIFIED_POLICY",
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
        ),
        notes=(
            "Screening only. Any winner "
            "requires independent confirmatory freeze."
        ),
    ),
    EvidenceRegistration(
        experiment_id=(
            "PREDICTABILITY_SHADOW_ROUTER_V0"
        ),
        display_name=(
            "1X2 Predictability Shadow Router v0"
        ),
        market=MarketScope.ONE_X_TWO,
        role=EvidenceRole.PREDICTABILITY_ROUTER,
        scientific_status=(
            ScientificStatus.REJECTED
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
        ),
        artifact_dir=(
            "product/"
            "predictability_shadow_router_v0"
        ),
        freeze_file="freeze.json",
        candidate_file="selections.jsonl",
        settlement_file="settlements.jsonl",
        dependencies=(
            "M16G",
            "TELEGRAM_QUALIFIED_POLICY",
            "PREDICTABILITY_PROFILE_V0_2_1",
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
        ),
        notes=(
            "Superseded pre-outcome by v0.1 because "
            "v0 evaluation identity omitted routing "
            "feature-state revision."
        ),
    ),

    EvidenceRegistration(
        experiment_id=(
            "PREDICTABILITY_SHADOW_ROUTER_V01"
        ),
        display_name=(
            "1X2 Predictability Shadow Router v0.1"
        ),
        market=MarketScope.ONE_X_TWO,
        role=EvidenceRole.PREDICTABILITY_ROUTER,
        scientific_status=(
            ScientificStatus.PROSPECTIVE_SCREENING
        ),
        permissions=EvidencePermissions(
            research_analysis=True,
            prospective_shadow=True,
            selector_screening=True,
        ),
        artifact_dir=(
            "product/"
            "predictability_shadow_router_v01"
        ),
        freeze_file="freeze.json",
        candidate_file="selections.jsonl",
        settlement_file="settlements.jsonl",
        dependencies=(
            "M16G",
            "TELEGRAM_QUALIFIED_POLICY",
            "PREDICTABILITY_PROFILE_V0_2_1",
        ),
        checkpoints=(
            100,
            250,
            500,
        ),
        contract_hash_keys=(
            "sha256",
        ),
        notes=(
            "State-revision-aware prospective "
            "router screening only."
        ),
    ),

)


_HASH_KEYS = (
    "sha256",
    "freeze_sha256",
    "m16g_freeze_sha256",
    "m16l_freeze_sha256",
    "m16d_freeze_sha256",
    "m17c_freeze_sha256",
    "m17d_freeze_sha256",
)


def _read_json(
    path: Path,
) -> dict:
    return json.loads(
        path.read_text(
            encoding="utf-8",
        )
    )


def _first_jsonl_row(
    path: Path,
) -> dict | None:
    if not path.exists():
        return None

    with path.open(
        "r",
        encoding="utf-8",
    ) as handle:

        for line in handle:
            line = line.strip()

            if line:
                return json.loads(
                    line
                )

    return None


def _count_jsonl(
    path: Path | None,
) -> int | None:
    if (
        path is None
        or not path.exists()
    ):
        return None

    count = 0

    with path.open(
        "r",
        encoding="utf-8",
    ) as handle:

        for line in handle:

            if line.strip():
                count += 1

    return count


def _file_sha256(
    path: Path,
) -> str:
    digest = hashlib.sha256()

    with path.open(
        "rb",
    ) as handle:

        for chunk in iter(
            lambda: handle.read(
                1024 * 1024
            ),
            b"",
        ):
            digest.update(
                chunk
            )

    return digest.hexdigest()


def _extract_hash(
    freeze_payload: dict,
    candidate_row: dict | None,
    freeze_path: Path,
    preferred_keys: tuple[str, ...] = (),
) -> tuple[
    str | None,
    str | None,
]:
    keys = preferred_keys or _HASH_KEYS

    # First look only for keys explicitly declared as
    # belonging to this experiment.
    for key in keys:

        value = freeze_payload.get(
            key
        )

        if isinstance(
            value,
            str,
        ) and value:
            return (
                value,
                f"freeze:{key}",
            )

    if candidate_row:

        for key in keys:

            value = candidate_row.get(
                key
            )

            if isinstance(
                value,
                str,
            ) and value:
                return (
                    value,
                    f"candidate:{key}",
                )

    if freeze_path.exists():
        return (
            _file_sha256(
                freeze_path
            ),
            "freeze:file_sha256",
        )

    return (
        None,
        None,
    )


def _runtime_checkpoints(
    registration: EvidenceRegistration,
    freeze_payload: dict,
) -> tuple[int, ...]:
    raw = freeze_payload.get(
        "checkpoints"
    )

    if isinstance(
        raw,
        list,
    ):
        values = []

        for item in raw:

            try:
                values.append(
                    int(item)
                )
            except (
                TypeError,
                ValueError,
            ):
                pass

        if values:
            return tuple(
                values
            )

    return registration.checkpoints


class EvidenceRegistry:
    """
    Research control-plane registry.

    Important:
    runtime N/checkpoints NEVER auto-promote scientific_status
    or permissions.
    """

    def __init__(
        self,
        *,
        artifact_root: Path | str = Path(
            "artifacts"
        ),
        registrations: Iterable[
            EvidenceRegistration
        ] = REGISTRATIONS,
    ):
        self.artifact_root = Path(
            artifact_root
        )

        self._registrations = {
            item.experiment_id: item
            for item in registrations
        }

        self.validate()

    def validate(self) -> None:
        ids = [
            item.experiment_id
            for item in self._registrations.values()
        ]

        if len(ids) != len(set(ids)):
            raise ValueError(
                "Duplicate evidence experiment_id"
            )

        for item in self._registrations.values():

            if (
                item.permissions.product_enabled()
                and item.scientific_status
                != ScientificStatus.PRODUCT_ELIGIBLE
            ):
                raise ValueError(
                    f"{item.experiment_id}: "
                    "product permission granted "
                    "without PRODUCT_ELIGIBLE status"
                )

    def registrations(
        self,
    ) -> tuple[
        EvidenceRegistration,
        ...,
    ]:
        return tuple(
            self._registrations.values()
        )

    def get(
        self,
        experiment_id: str,
    ) -> EvidenceRegistration:
        return self._registrations[
            experiment_id
        ]

    def runtime(
        self,
        experiment_id: str,
    ) -> EvidenceRuntimeState:
        item = self.get(
            experiment_id
        )

        directory = (
            self.artifact_root
            / item.artifact_dir
        )

        freeze_path = (
            directory
            / item.freeze_file
        )

        candidate_path = (
            directory
            / item.candidate_file
            if item.candidate_file
            else None
        )

        settlement_path = (
            directory
            / item.settlement_file
            if item.settlement_file
            else None
        )

        freeze_payload = (
            _read_json(
                freeze_path
            )
            if freeze_path.exists()
            else {}
        )

        candidate_row = (
            _first_jsonl_row(
                candidate_path
            )
            if candidate_path
            else None
        )

        contract_hash, hash_origin = (
            _extract_hash(
                freeze_payload,
                candidate_row,
                freeze_path,
                item.contract_hash_keys,
            )
        )

        candidate_n = (
            _count_jsonl(
                candidate_path
            )
        )

        settlement_n = (
            _count_jsonl(
                settlement_path
            )
        )

        checkpoints = (
            _runtime_checkpoints(
                item,
                freeze_payload,
            )
        )

        next_checkpoint = None

        if settlement_n is not None:

            next_checkpoint = next(
                (
                    checkpoint
                    for checkpoint
                    in checkpoints
                    if settlement_n
                    < checkpoint
                ),
                None,
            )

        return EvidenceRuntimeState(
            experiment_id=(
                item.experiment_id
            ),
            scientific_status=(
                item.scientific_status
            ),
            permissions=(
                item.permissions
            ),
            artifact_available=(
                directory.exists()
            ),
            freeze_available=(
                freeze_path.exists()
            ),
            frozen_at=(
                freeze_payload.get(
                    "frozen_at"
                )
                or freeze_payload.get(
                    "freeze_at"
                )
            ),
            source_commit=(
                freeze_payload.get(
                    "source_commit"
                )
            ),
            contract_hash=(
                contract_hash
            ),
            contract_hash_origin=(
                hash_origin
            ),
            candidate_n=(
                candidate_n
            ),
            settlement_n=(
                settlement_n
            ),
            checkpoints=(
                checkpoints
            ),
            next_checkpoint=(
                next_checkpoint
            ),
            dependencies=(
                item.dependencies
            ),
        )

    def all_runtime(
        self,
    ) -> tuple[
        EvidenceRuntimeState,
        ...,
    ]:
        return tuple(
            self.runtime(
                item.experiment_id
            )
            for item in self.registrations()
        )

    def snapshot(
        self,
    ) -> dict:
        return {
            "registry_version":
                "evidence_registry_v1",

            "experiments": [
                state.to_dict()
                for state in self.all_runtime()
            ],
        }


def default_registry(
    artifact_root: Path | str = Path(
        "artifacts"
    ),
) -> EvidenceRegistry:
    return EvidenceRegistry(
        artifact_root=(
            artifact_root
        )
    )
