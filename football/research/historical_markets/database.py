"""Read-only canonical identity evidence, saved separately for deterministic replay."""
from datetime import datetime, timezone
import json
from pathlib import Path
from django.db import connection, transaction
from football.models import ExternalMatchId, ExternalTournamentId
from .source import write_json, sha


def export_identities(output, league_ids):
    output = Path(output); output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError('Identity freeze exists; use another path or replay it')
    now = datetime.now(timezone.utc).isoformat()
    with transaction.atomic():
        if connection.vendor == 'postgresql':
            with connection.cursor() as c:
                c.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        mappings = list(ExternalTournamentId.objects.filter(provider='api_football', external_id__in=league_ids).values(
            'external_id','tournament_id','tournament__name','tournament__raw_data'))
        tids = [r['tournament_id'] for r in mappings]
        fields = ['match_id','external_id','match__tournament_id','match__tournament__name','match__season_id','match__season__name',
                  'match__start_timestamp','match__status','match__home_team_id','match__away_team_id',
                  'match__home_team__name','match__away_team__name','match__home_score','match__away_score',
                  'match__raw_data__api_football__fixture','match__raw_data__api_football__league',
                  'match__raw_data__api_football__teams','match__raw_data__api_football__goals',
                  'match__raw_data__api_football__score']
        qs = ExternalMatchId.objects.filter(provider='api_football',match__tournament_id__in=tids).order_by('match_id','external_id').values(*fields)
        n = 0
        temp = output.with_suffix('.tmp')
        with temp.open('w') as f:
            for row in qs.iterator(chunk_size=2000):
                f.write(json.dumps(row,sort_keys=True,default=lambda x:x.isoformat(),allow_nan=False)+'\n'); n += 1
        temp.replace(output)
    meta = dict(retrieved_at=now, rows=n, sha256=sha(output.read_bytes()), league_ids=sorted(league_ids),
                competitions=mappings, read_only=True)
    write_json(output.with_suffix('.metadata.json'),meta)
    return meta
