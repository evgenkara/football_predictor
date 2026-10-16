"""Mass-produce real Player Center cards from already indexed fixture RAW.

No API calls, no production writes, no fabricated season statistics.
Publication is restricted to verified current/previous tournament seasons.
"""
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max

from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.archive_projection import (
    project_fixture_player_cards, project_team_squad_player_cards,
)
from provider_data.product_delivery import FIRST_DATE
from provider_data.publication_policy import eligible_native_matches


class Command(BaseCommand):
    help = "Offline player profile backfill from saved club squads and verified fixtures; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--max-observations", type=int, default=0,
                            help="0 = all observations at startup high-watermark")

    def handle(self, *args, **opts):
        after, maximum = opts["after_id"], opts["max_observations"]
        if after < 0 or maximum < 0:
            raise CommandError("Negative cursor or limit")

        base = ProviderArchiveEntityObservation.objects.filter(
            provider__slug="api_football",
            entity_type__in=("match_lineups", "match_players", "team_squad"),
            observed_at__date__gte=FIRST_DATE,
        )
        upper = base.aggregate(high=Max("pk"))["high"] or 0
        query = (base.filter(pk__gt=after, pk__lte=upper)
                 .select_related("provider", "receipt")
                 .order_by("pk"))
        if not opts["apply"]:
            self.stdout.write(
                f"PLAYER CARDS: source_observations={query.count()} "
                f"cursor={after} high_watermark={upper} "
                "HTTP=0 DB_WRITES=0 (add --apply to populate)."
            )
            return

        scanned = eligible = emitted = 0
        cursor = after
        while True:
            n = min(100, maximum - scanned) if maximum else 100
            if n <= 0:
                break
            batch = list(query.filter(pk__gt=cursor)[:n])
            if not batch:
                break
            # Match-derived cards require verified safe in-season fixtures.
            # Registered club players retain their own exact provider IDs
            # and are not subject to the match-specific season rule.
            allowed = eligible_native_matches(batch)
            for obs in batch:
                cursor = obs.pk
                scanned += 1
                if obs.entity_type == "team_squad":
                    eligible += 1
                    emitted += project_team_squad_player_cards(obs)
                elif (obs.provider_id, obs.external_id) in allowed:
                    eligible += 1
                    emitted += project_fixture_player_cards(obs)
            if scanned % 5000 == 0:
                self.stdout.write(
                    f"PLAYER CARDS progress={scanned} eligible={eligible} "
                    f"candidates={emitted} cursor={cursor}"
                )
        self.stdout.write(self.style.SUCCESS(
            f"PLAYER CARDS: scanned={scanned} eligible_sources={eligible} "
            f"candidate_player_rows={emitted} cursor={cursor} "
            f"high_watermark={upper} HTTP=0"
        ))
