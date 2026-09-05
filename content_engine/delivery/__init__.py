"""Provider-neutral platform delivery contracts.

CP-004 stops at the adapter boundary.  It contains no configured production
adapter, credential lookup, transport, worker, retry loop, or job state mutation.
"""

from content_engine.delivery.adapters import (
    PlatformAdapter,
    RecordingPlatformAdapter,
)
from content_engine.delivery.errors import (
    AdapterCapabilityError,
    AdapterConfigurationError,
    AdapterError,
    AdapterPermanentError,
    AdapterTransientError,
    AdapterUncertainError,
    PublicationClaimError,
    PublicationClaimOwnershipError,
    PublicationWorkerError,
)
from content_engine.delivery.models import (
    AdapterCapabilities,
    AdapterDeliveryResult,
    PreparedDelivery,
)
from content_engine.delivery.registry import PlatformAdapterRegistry
from content_engine.delivery.services import (
    deliver_with_adapter,
    prepare_claimed_publication_delivery,
    prepare_publication_delivery,
)
from content_engine.delivery.worker import (
    DELIVERY_LEASE_DURATION,
    DELIVERY_RETRY_POLICY,
    ClaimedDelivery,
    DeliveryRetryPolicy,
    PublicationProcessingResult,
    StaleClaimRecoveryResult,
    WorkerBatchResult,
    claim_due_publication,
    finalize_publication_failure,
    finalize_publication_success,
    find_due_publications,
    process_due_publications,
    process_publication_job,
    recover_stale_publication_claims,
)

__all__ = [
    "AdapterCapabilities",
    "AdapterCapabilityError",
    "AdapterConfigurationError",
    "AdapterDeliveryResult",
    "AdapterError",
    "AdapterPermanentError",
    "AdapterTransientError",
    "AdapterUncertainError",
    "PlatformAdapter",
    "PlatformAdapterRegistry",
    "PreparedDelivery",
    "PublicationClaimError",
    "PublicationClaimOwnershipError",
    "PublicationWorkerError",
    "RecordingPlatformAdapter",
    "deliver_with_adapter",
    "DELIVERY_LEASE_DURATION",
    "DELIVERY_RETRY_POLICY",
    "ClaimedDelivery",
    "DeliveryRetryPolicy",
    "PublicationProcessingResult",
    "StaleClaimRecoveryResult",
    "WorkerBatchResult",
    "claim_due_publication",
    "finalize_publication_failure",
    "finalize_publication_success",
    "find_due_publications",
    "process_due_publications",
    "process_publication_job",
    "recover_stale_publication_claims",
    "prepare_claimed_publication_delivery",
    "prepare_publication_delivery",
]
