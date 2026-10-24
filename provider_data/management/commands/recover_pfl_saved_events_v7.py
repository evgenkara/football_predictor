"""PFL v7: replay previously saved source-real RAW, no provider HTTP.

Keep the v5/v6 recovery machinery and its exact-match Product Sync export,
while current parser provenance is v7.
"""
from provider_data.management.commands.recover_pfl_saved_events_v5 import (
    Command as BaseRecoveryCommand,
    recover,
)


class Command(BaseRecoveryCommand):
    help = "Recover still missing verified PFL events from saved RAW via v7; HTTP=0"
