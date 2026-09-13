"""Explicit repair of missing historical raw blocks; never discovery or Match edits."""
from datetime import datetime, time, timedelta, timezone

from django.db.models import Count
from django.utils.dateparse import parse_datetime

from data_collector.api_football.archive_policy import RAW_TYPES, completion_blockers
from data_collector.api_football.global_collector import GlobalApiFootballCollector
from football.models import ExternalMatchId, ExternalTeamId, RawMatchData

MAX_FIXTURE_IDS = 200


def repair_plan(cursor, fixture_ids):
    blockers = completion_blockers(cursor)
    if blockers:
        raise ValueError('Repair requires a verified completed cursor: ' + ', '.join(blockers))
    if not isinstance(fixture_ids, list) or not 1 <= len(fixture_ids) <= MAX_FIXTURE_IDS:
        raise ValueError('Provide between 1 and 200 explicit fixture IDs')
    if any(type(x) not in (int, str) or not str(x).isdigit() or int(x) <= 0 for x in fixture_ids):
        raise ValueError('Fixture IDs must be positive integers')
    ids = sorted({str(int(x)) for x in fixture_ids}, key=int)
    links = list(ExternalMatchId.objects.filter(provider='api_football', external_id__in=ids).select_related('match'))
    if {x.external_id for x in links} != set(ids) or len({x.match_id for x in links}) != len(ids):
        raise ValueError('Missing or conflicting stored fixture identity; no discovery allowed')
    start = datetime.combine(cursor.start_date, time.min, timezone.utc)
    end = datetime.combine(cursor.end_date + timedelta(days=1), time.min, timezone.utc)
    if any(not start <= x.match.start_timestamp < end for x in links):
        raise ValueError('Post-archive and pre-archive fixtures are outside historical repair')
    mids = [x.match_id for x in links]
    duplicate = ExternalMatchId.objects.filter(provider='api_football',match_id__in=mids).values('match_id').annotate(n=Count('id')).filter(n__gt=1).exists()
    if duplicate:
        raise ValueError('Multiple provider fixture identities for a canonical match')
    present = {}
    for mid, kind in RawMatchData.objects.filter(provider='api_football',match_id__in=mids,data_type__in=RAW_TYPES).values_list('match_id','data_type'):
        present.setdefault(mid,set()).add(kind)
    return [dict(fixture_id=x.external_id,match_id=x.match_id,missing_types=sorted(set(RAW_TYPES)-present.get(x.match_id,set())))
            for x in sorted(links,key=lambda x:int(x.external_id)) if set(RAW_TYPES)-present.get(x.match_id,set())]


def expected_identities(plan):
    links = list(ExternalMatchId.objects.filter(provider='api_football',external_id__in=[r['fixture_id'] for r in plan]).select_related('match'))
    tids = {getattr(x.match,side+'_team_id') for x in links for side in ('home','away')}
    mappings = {}
    for tid, external in ExternalTeamId.objects.filter(provider='api_football',team_id__in=tids).values_list('team_id','external_id'):
        mappings.setdefault(tid,[]).append(str(external))
    result = {}
    for link in links:
        teams = [mappings.get(getattr(link.match,side+'_team_id'),[]) for side in ('home','away')]
        if any(len(ids)!=1 for ids in teams):
            raise ValueError('Missing or ambiguous canonical team mapping; manual identity review required')
        result[link.external_id] = dict(kickoff=link.match.start_timestamp, home=teams[0][0], away=teams[1][0])
    return result


def validate_repair_response(data, expected):
    if not isinstance(data,dict) or data.get('errors') or not isinstance(data.get('response'),list):
        raise ValueError('Invalid fixture repair response')
    seen = set()
    for row in data['response']:
        if (not isinstance(row, dict) or not isinstance(row.get('fixture'), dict)
                or not isinstance(row.get('teams'), dict)):
            raise ValueError('Unsupported repair fixture shape')
        fixture = row['fixture']
        fid = str(fixture.get('id'))
        if fid not in expected or fid in seen:
            raise ValueError('Unexpected or duplicate fixture in repair response')
        seen.add(fid)
        kickoff = parse_datetime(fixture.get('date') or '')
        if kickoff is None or kickoff.tzinfo is None or kickoff != expected[fid]['kickoff']:
            raise ValueError('Repair kickoff identity conflict')
        for side in ('home','away'):
            team = row['teams'].get(side)
            if not isinstance(team, dict) or str(team.get('id')) != expected[fid][side]:
                raise ValueError('Repair team identity conflict')
        for field in ('events','statistics','lineups','players'):
            if field in row and row[field] is not None and not isinstance(row[field],list):
                raise ValueError('Unsupported repair subresource shape')
    if seen != set(expected):
        raise ValueError('Repair response missing requested fixture IDs')


class ArchiveRepairCollector(GlobalApiFootballCollector):
    """Reuse envelope construction, retaining all existing canonical and raw rows."""
    def _refresh_match(self, match, row):
        pass

    @staticmethod
    def _store_raw(match, data_type, data):
        RawMatchData.objects.get_or_create(match=match,provider='api_football',data_type=data_type,defaults={'data':data})
