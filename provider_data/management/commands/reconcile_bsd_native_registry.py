"""One offline BSD/API entity registry: country facts -> league -> club -> fixture.

Use existing canonical Django object IDs, not a parallel mutable ID graph.
Country is an independent source-owned ISO/name fact; this project has no
Country model. Player is still provider-native (no canonical Player model);
do not invent cross-provider player identity without player-level evidence.
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count

from football.models import ExternalTournamentId
from provider_data.models import ProviderEntityLink, ProviderMatchLink
from provider_data.services.bsd_team_first_identity import (
    apply_team_first, team_first_candidates, _league_country,
)
from provider_data.services.bsd_tournament_identity_bridge import (
    apply_tournament_candidates, tournament_candidates,
)


class Command(BaseCommand):
    help = "Use existing immutable BSD/API IDs for offline tournament/team registry; HTTP=0"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--tournament-after-id", type=int, default=0)
        parser.add_argument("--tournament-limit", type=int, default=1000)
        parser.add_argument("--team-after-id", type=int, default=0)
        parser.add_argument("--team-limit", type=int, default=5000)

    def handle(self, *args, **opts):
        try:
            league_counts, leagues = tournament_candidates(
                after_id=opts["tournament_after_id"],
                limit=opts["tournament_limit"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write("UNIFIED REGISTRY TOURNAMENTS: " +
            " ".join(f"{key}={value}" for key, value in
                     sorted(league_counts.items())))
        self.stdout.write("TOURNAMENT EXAMPLES: " +
            repr([(p["bsd_tournament_id"], p["api_tournament_id"],
                   p["canonical_tournament_id"])
                  for p in leagues[:8]]))

        # Country is a factual namespace; do not create fictitious
        # Country objects or infer provenance from league names.
        country_codes = set()
        country_names = set()
        source_leagues = ProviderEntityLink.objects.filter(
            provider__slug="bsd_football", entity_type="tournament",
        ).only("evidence").iterator(chunk_size=1000)
        for league in source_leagues:
            codes, names = _league_country(league)
            country_codes.update(codes)
            country_names.update(names)
        self.stdout.write(
            f"UNIFIED REGISTRY COUNTRIES: native_iso_codes={len(country_codes)} "
            f"native_names={len(country_names)} canonical_country_table=none"
        )

        if opts["apply"]:
            promoted = apply_tournament_candidates(leagues)
            self.stdout.write("UNIFIED REGISTRY TOURNAMENT APPLY: " +
                " ".join(f"{key}={value}" for key, value in
                         sorted(promoted.items())))
        try:
            team_counts, teams = team_first_candidates(
                after_id=opts["team_after_id"], limit=opts["team_limit"],
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write("UNIFIED REGISTRY CLUBS: " +
            " ".join(f"{key}={value}" for key, value in
                     sorted(team_counts.items())))
        if opts["apply"]:
            promoted = apply_team_first(teams)
            self.stdout.write("UNIFIED REGISTRY CLUB APPLY: " +
                " ".join(f"{key}={value}" for key, value in
                         sorted(promoted.items())))

        verified = ProviderEntityLink.objects.filter(
            provider__slug="bsd_football", is_verified=True,
            decision="accepted",
        ).values("entity_type").annotate(n=Count("id")).order_by("entity_type")
        self.stdout.write(
            "UNIFIED REGISTRY VERIFIED ENTITIES: " +
            repr({r["entity_type"]: r["n"] for r in verified})
        )
        bsd_verified_fixtures = ProviderMatchLink.objects.filter(
            provider__slug="bsd_football", is_safe=True, is_verified=True,
        ).count()
        self.stdout.write(
            f"UNIFIED REGISTRY MATCHES: bsd_verified={bsd_verified_fixtures}"
        )
        self.stdout.write(
            "UNIFIED REGISTRY PLAYERS: cross_provider=not_promoted "
            "reason=no_canonical_player_model"
        )
        self.stdout.write(
            "UNIFIED REGISTRY RESULT: HTTP=0 QUOTA_DEBITS=0 "
            "VPS=UNTOUCHED MODE=" +
            ("APPLY" if opts["apply"] else "PREVIEW DB_WRITES=0")
        )
