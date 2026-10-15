from datetime import timedelta

from django.db.models import Q
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Team

from web.services.team_center import (
    team_logo,
    team_url,
)
from web.services.tournaments import tournament_presentation
from web.templatetags.entity_names import (
    curated_team_search_aliases, identity_team_search_records, team_name_i18n,
)


def _normalized(value):
    return " ".join(
        (value or "")
        .casefold()
        .split()
    )


def _name_rank(name, query):
    name = _normalized(name)
    query = _normalized(query)

    if name == query:
        return 0

    if name.startswith(query):
        return 1

    if any(
        word.startswith(query)
        for word in name.split()
    ):
        return 2

    if query in name:
        return 3

    return 4


def _team_candidates(query):
    tokens = [
        token
        for token
        in query.split()
        if len(token) >= 2
    ]

    reviewed = curated_team_search_aliases(query)
    # The same PK can identify a different club in a test or imported DB.
    # Every ID search candidate must match its reviewed identity signature.
    reviewed_id_query = Q(pk__in=())
    for team_id, canonical_name, country, gender in identity_team_search_records(query):
        reviewed_id_query |= (
            Q(pk=team_id)
            & Q(name__iexact=canonical_name)
            & Q(country_code__iexact=country)
            & Q(gender__iexact=gender)
        )
    whole = (
        reviewed_id_query
        | Q(name__icontains=query)
        | Q(short_name__icontains=query)
        | Q(name__in=reviewed)
        | Q(short_name__in=reviewed)
    )

    token_query = Q()

    if tokens:
        token_query = Q()

        for token in tokens:
            token_query &= (
                Q(name__icontains=token)
                | Q(
                    short_name__icontains=token
                )
            )

    queryset = (
        Team.objects
        .filter(
            whole | token_query
        )
        .only(
            "id",
            "name",
            "slug",
            "short_name",
            "country_code",
            "gender",
            "raw_data",
        )
        .distinct()[:50]
    )

    teams = list(queryset)

    teams.sort(
        key=lambda team: (
            min(
                _name_rank(team.name, query),
                _name_rank(team_name_i18n(team), query),
            ),
            team.name.casefold(),
        )
    )

    return teams


def search_api(request):
    query = (
        request.GET
        .get("q", "")
        .strip()
    )

    if len(query) < 2:
        return JsonResponse(
            {
                "query": query,
                "teams": [],
                "matches": [],
            }
        )

    teams = _team_candidates(
        query
    )

    team_results = []

    for team in teams[:6]:
        team_results.append(
            {
                "id": team.pk,
                "name": team_name_i18n(team),
                "canonical_name": team.name,
                "country": (
                    team.country_code
                    or ""
                ),
                "logo": team_logo(
                    team
                ),
                "url": team_url(
                    team
                ),
            }
        )

    candidate_team_ids = [
        team.pk
        for team in teams[:25]
    ]

    matches = []

    if candidate_team_ids:
        now = timezone.now()

        match_qs = (
            Match.objects
            .filter(
                Q(
                    home_team_id__in=
                    candidate_team_ids
                )
                | Q(
                    away_team_id__in=
                    candidate_team_ids
                ),
                start_timestamp__gte=(
                    now
                    - timedelta(days=45)
                ),
                start_timestamp__lte=(
                    now
                    + timedelta(days=90)
                ),
            )
            .select_related(
                "home_team",
                "away_team",
                "tournament",
            )
            .order_by(
                "-start_timestamp"
            )[:30]
        )

        ranked = list(match_qs)

        ranked.sort(
            key=lambda match: (
                abs(
                    (
                        match.start_timestamp
                        - now
                    ).total_seconds()
                ),
                match.pk,
            )
        )

        for match in ranked[:6]:
            tournament = (
                tournament_presentation(
                    match.tournament
                ).title
                if match.tournament_id
                else ""
            )

            matches.append(
                {
                    "id": match.pk,
                    "home": team_name_i18n(match.home_team),
                    "away": team_name_i18n(match.away_team),
                    "tournament": tournament,
                    "kickoff": (
                        match.start_timestamp
                        .isoformat()
                    ),
                    "url": reverse(
                        "web:match-detail",
                        kwargs={
                            "match_id":
                                match.pk,
                        },
                    ),
                }
            )

    return JsonResponse(
        {
            "query": query,
            "teams": team_results,
            "matches": matches,
        }
    )
