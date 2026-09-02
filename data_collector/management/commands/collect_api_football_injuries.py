from data_collector.management.commands._prospective_context import (
    ProspectiveContextCommand,
)


class Command(ProspectiveContextCommand):
    help = (
        "Capture prospective API-Football injury snapshots "
        "in the operational T-24 window."
    )
    kind = "injuries"
    title = "API-FOOTBALL INJURIES RESULT"
