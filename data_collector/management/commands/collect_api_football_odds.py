from data_collector.management.commands._prospective_context import (
    ProspectiveContextCommand,
)


class Command(ProspectiveContextCommand):
    help = (
        "Capture prospective API-Football pre-match odds snapshots "
        "in the operational T-24 window."
    )
    kind = "odds"
    title = "API-FOOTBALL ODDS RESULT"
