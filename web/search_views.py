from datetime import timedelta

from django.db import DatabaseError, connection, transaction
from django.db.models import Q
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Team

from web.services.team_center import (
    team_logo,
    team_url,
)
from provider_data.product_models import ProviderProductEntity
from provider_data.models import ProviderEntityLink
from provider_data.models import ProviderEntityLink
from web.services.media import player_photo_url
from web.services.native_player_sections import (
    PLAYER_CARD_ENDPOINTS, _source_player, player_url,
    published_player_ids,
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


def _linked_player_candidates(query):
    """Use the small canonical native-ID/name ledger before large JSONB data.

    Only link to an actual published, ID-verified API-Football player page.
    This is read-only, bounded, and performs no provider network requests.
    """
    rows = list(
        ProviderEntityLink.objects.filter(
            provider__slug="api_football",
            entity_type="player",
            external_name__icontains=query,
        ).only("external_id", "external_name")[:100]
    )
    candidates = {}
    for row in rows:
        player_id = str(row.external_id or "")
        if not player_id.isdecimal() or int(player_id) <= 0:
            continue
        name = str(row.external_name or "").strip()
        if not name:
            continue
        candidates.setdefault(player_id, name)
    valid = published_player_ids(candidates)
    result = []
    for player_id, name in candidates.items():
        if player_id not in valid:
            continue
        result.append({
            "id": int(player_id),
            "name": name[:160],
            "canonical_name": name[:160],
            "nationality": "",
            "photo": player_photo_url(player_id, None),
            "url": player_url(player_id),
        })
    result.sort(key=lambda p: (_name_rank(p["name"], query), p["name"].casefold(), p["id"]))
    return result[:6]


def _player_candidates(query):
    """Search provider-native player cards without blocking team or match results."""
    linked = []
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '800ms'")
            linked = _linked_player_candidates(query)
    except DatabaseError:
        pass

    # For popular or short queries, avoid probing a large JSONB table.
    if len(linked) >= 6 or (len(query) < 3 and not query.isdecimal()):
        return linked

    fallback = []
    try:
        with transaction.atomic():
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '600ms'")
            fallback = _query_player_candidates(query)
    except DatabaseError:
        pass
    combined = {player["id"]: player for player in fallback}
    combined.update({player["id"]: player for player in linked})
    result = list(combined.values())
    result.sort(key=lambda p: (_name_rank(p["name"], query), p["name"].casefold(), p["id"]))
    return result[:6]

def _query_player_candidates(query):
    """Search public, provider-native player cards already delivered to VPS.

    No provider HTTP, no name-based provider identity matching and no full
    archive scanning. PostgreSQL DISTINCT ON avoids season-scope duplicates.
    A source payload must still match its own API-Football player ID.
    """
    # The entity-link table already stores provider-native player names.
    # Search this narrower registry, then use indexed external IDs for
    # authoritative, published Player Center cards. Avoid a whole-archive
    # JSONB name scan and a global DISTINCT ON over projection rows.
    if query.isdecimal() and len(query) <= 12 and int(query) > 0:
        native_ids = [query]
    else:
        native_ids = list(
            ProviderEntityLink.objects.filter(
                provider__slug="api_football",
                entity_type="player",
                external_name__icontains=query,
            ).order_by("pk").values_list("external_id", flat=True)[:80]
        )
    native_ids = [
        key for key in native_ids
        if str(key).isdigit() and int(key) > 0
    ]
    if not native_ids:
        return []

    rows = (
        ProviderProductEntity.objects.filter(
            provider_slug="api_football",
            entity_type="player",
            source_endpoint__in=PLAYER_CARD_ENDPOINTS,
            external_id__in=native_ids,
        )
        .only("external_id", "source_endpoint", "data", "observed_at")
        .order_by("external_id", "-observed_at")
        .distinct("external_id")[:120]
    )

    players = []
    for row in rows:
        if not str(row.external_id).isdigit() or int(row.external_id) <= 0:
            continue
        player = _source_player(row, row.external_id)
        if not player:
            continue
        name = player.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        url = player_url(row.external_id)
        if not url:
            continue
        # Keep the result URL in the same provider namespace as Player Center.
        players.append({
            "id": int(row.external_id),
            "name": name.strip()[:160],
            "canonical_name": name.strip()[:160],
            "nationality": (
                player.get("nationality", "").strip()[:80]
                if isinstance(player.get("nationality"), str) else ""
            ),
            "photo": player_photo_url(row.external_id, player.get("photo")),
            "url": url,
            "_rank": min(
                _name_rank(field, query)
                for field in (
                    name, player.get("firstname"), player.get("lastname"),
                )
                if isinstance(field, str)
            ),
        })
    players.sort(key=lambda p: (p["_rank"], p["name"].casefold(), p["id"]))
    return [{key: value for key, value in p.items() if key != "_rank"}
            for p in players[:6]]


def search_data(raw_query):
    """One safe search contract shared by web and Android.

    Run player JSON lookups inside a limited read-only transaction so a
    large player archive cannot block all team/match search results.
    """
    query = str(raw_query or "").strip()

    if len(query) < 2:
        return {
            "query": query,
            "teams": [],
            "players": [],
            "matches": [],
        }

    # Bound JSONB searches; querying two characters is useful for known
    # players, but unbounded arbitrary strings are not.
    query = query[:80]
    teams = _team_candidates(
        query
    )

    # Independent bounded query: a player timeout must not hide team results.
    players = _player_candidates(query)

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

    return {
        "query": query,
        "teams": team_results,
        "players": players,
        "matches": matches,
    }


def search_api(request):
    return JsonResponse(search_data(request.GET.get("q", "")))
