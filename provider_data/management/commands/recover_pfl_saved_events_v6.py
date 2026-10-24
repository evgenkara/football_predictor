"""v6 entrypoint: reuse offline saved PFL RAW recovery, no HTTP."""
from provider_data.management.commands.recover_pfl_saved_events_v5 import (
    Command as V5Command,
    recover,
)


class Command(V5Command):
    help = "Official PFL v6 verified saved RAW -> missing timelines; provider HTTP=0"
