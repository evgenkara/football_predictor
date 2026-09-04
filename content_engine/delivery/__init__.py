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
)
from content_engine.delivery.models import (
    AdapterCapabilities,
    AdapterDeliveryResult,
    PreparedDelivery,
)
from content_engine.delivery.registry import PlatformAdapterRegistry
from content_engine.delivery.services import (
    deliver_with_adapter,
    prepare_publication_delivery,
)

__all__ = [
    "AdapterCapabilities",
    "AdapterCapabilityError",
    "AdapterConfigurationError",
    "AdapterDeliveryResult",
    "AdapterError",
    "AdapterPermanentError",
    "AdapterTransientError",
    "PlatformAdapter",
    "PlatformAdapterRegistry",
    "PreparedDelivery",
    "RecordingPlatformAdapter",
    "deliver_with_adapter",
    "prepare_publication_delivery",
]
