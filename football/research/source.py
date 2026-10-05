"""Database adapter. Current-state extraction is never historical reconstruction."""
from collections import defaultdict
from datetime import timezone
import json

from django.db import connection, transaction
from django.db.models import Min, Q, Count
from django.core.serializers.json import DjangoJSONEncoder
from football.models import Match, ExternalMatchId, ExternalTeamId, ExternalTournamentId, ExternalSeasonId
from predictions.models import ApiFootballOddsSnapshot, ApiFootballOddsCollectionState
from football.research.cohort import dt


_JSON_ENCODER = DjangoJSONEncoder()


def _json_value(value):
    """Match the old whole-source JSON normalization without duplicating raw JSON trees."""
    if value is None or isinstance(value, (str, int, float, bool, dict, list)):
        return value
    if isinstance(value, tuple):
        return list(value)
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return _JSON_ENCODER.default(value)


def _json_row(row):
    return {key: _json_value(value) for key, value in row.items()}


def extract(as_of, start=None, observation_start=None):
    with transaction.atomic():
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        first = ApiFootballOddsSnapshot.objects.aggregate(first=Min('kickoff'))['first']
        if start is None:
            if first is None and observation_start is None:
                raise ValueError('No snapshots; specify --start for a coverage-only universe')
            start = (first or observation_start).astimezone(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0)
        if start >= as_of:
            raise ValueError('--start must precede --as-of')
        snapshot_ids = set(ApiFootballOddsSnapshot.objects.filter(kickoff__gte=start,kickoff__lte=as_of).values_list('match_id',flat=True))
        state_ids = set(ApiFootballOddsCollectionState.objects.filter(selected_kickoff__gte=start,selected_kickoff__lte=as_of).values_list('match_id',flat=True))
        period_ids = list(Match.objects.filter(start_timestamp__gte=start,start_timestamp__lte=as_of).values_list('pk',flat=True))
        provider_ids = set(ExternalMatchId.objects.filter(provider='api_football',match_id__in=period_ids).values_list('match_id',flat=True))
        observation_ids = set()
        if observation_start is not None:
            observation_ids.update(ApiFootballOddsSnapshot.objects.filter(
                captured_at__gte=observation_start, captured_at__lte=as_of).values_list('match_id', flat=True))
            observation_ids.update(ApiFootballOddsCollectionState.objects.filter(
                first_seen_at__gte=observation_start, first_seen_at__lte=as_of).values_list('match_id', flat=True))
        matches = list(Match.objects.filter(pk__in=provider_ids | snapshot_ids | state_ids | observation_ids)
                       .select_related('home_team','away_team','tournament','season').order_by('pk'))
        team_ids = {m.home_team_id for m in matches} | {m.away_team_id for m in matches}
        team_mappings = dict(ExternalTeamId.objects.filter(provider='api_football',team_id__in=team_ids).values_list('team_id','external_id'))
        league_mappings = dict(ExternalTournamentId.objects.filter(provider='api_football',tournament_id__in={m.tournament_id for m in matches}).values_list('tournament_id','external_id'))
        season_mappings = dict(ExternalSeasonId.objects.filter(provider='api_football',season_id__in={m.season_id for m in matches}).values_list('season_id','external_id'))
        mids = [m.pk for m in matches]
        mappings, snapshots = defaultdict(list), defaultdict(list)
        for mid, fid in ExternalMatchId.objects.filter(match_id__in=mids,provider='api_football').order_by('pk').values_list('match_id','external_id'):
            mappings[mid].append(fid)

        # classify() intentionally rejects matches having more than one stored
        # snapshot. Do not deserialize their large JSON payloads just to throw
        # them away moments later.
        snapshot_counts = dict(
            ApiFootballOddsSnapshot.objects
            .filter(match_id__in=mids)
            .values('match_id')
            .annotate(n=Count('id'))
            .values_list('match_id', 'n')
        )

        single_snapshot_mids = [
            mid for mid, n in snapshot_counts.items()
            if n == 1
        ]

        snapshot_qs = (
            ApiFootballOddsSnapshot.objects
            .filter(match_id__in=single_snapshot_mids)
            .order_by('pk')
            .values()
            .iterator(chunk_size=250)
        )
        for snapshot in snapshot_qs:
            snapshot = _json_row(snapshot)
            snapshots[snapshot['match_id']].append(snapshot)

        states = {
            state['match_id']: _json_row(state)
            for state in (
                ApiFootballOddsCollectionState.objects
                .filter(match_id__in=mids)
                .values()
                .iterator(chunk_size=500)
            )
        }
        candidates = []
        for m in matches:
            league = (m.raw_data.get('api_football') or {}).get('league') or {}
            record = {k:getattr(m,k) for k in ('id','start_timestamp','status','home_score','away_score',
                                             'raw_data','updated_at','tournament_id','season_id')}
            record.update(provider_home_team_id=team_mappings.get(m.home_team_id),
                          provider_away_team_id=team_mappings.get(m.away_team_id),
                          provider_league_id=league_mappings.get(m.tournament_id),
                          provider_season_id=season_mappings.get(m.season_id),
                          tournament_name=m.tournament.name,season_name=m.season.name,
                          country=m.tournament.country_code or league.get('country') or 'UNKNOWN',
                          home_team=dict(id=m.home_team_id,name=m.home_team.name),
                          away_team=dict(id=m.away_team_id,name=m.away_team.name))
            record = _json_row(record)
            candidates.append(dict(
                match=record,
                fixture_ids=mappings[m.pk],
                snapshots=snapshots[m.pk],
                snapshot_count=snapshot_counts.get(m.pk, 0),
                state=states.get(m.pk),
            ))
        source = dict(
            as_of=as_of.isoformat(),
            start=start.isoformat(),
            candidates=candidates,
            source_schema='memory-safe-snapshot-count-v2',
            semantics=(
                'current stored DB state; as_of is an eligibility/evidence cutoff, '
                'not a historical database rewind; multi-snapshot candidates retain '
                'count only because their odds payload is ineligible by policy'
            ),
        )
        if observation_start is not None:
            source['observation_start'] = observation_start.isoformat()
            source['population_extension'] = 'Also retain snapshots captured or states first selected through as_of, including future kickoffs'
        # Rows are normalized incrementally above. Avoid a whole-source
        # dumps/loads round-trip, which duplicates several GiB in memory.
        return source
