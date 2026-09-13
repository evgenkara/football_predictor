"""Source match identity/outcomes are separate from odds-only market objects."""
import re
import json
from .schemas import parse_date, season_year
from .markets import normalize_markets
from .source import sha


def normalize_row(record, entry, specs):
    values=record['values']; extra=entry['schema_family']=='EXTRA_LEAGUE_CSV'
    flags=list(record['structural_flags'])
    try: day=parse_date(values.get('Date',''))
    except ValueError: day=None;flags.append('MISSING_OR_INVALID_DATE')
    home=values.get('Home' if extra else 'HomeTeam','').strip()
    away=values.get('Away' if extra else 'AwayTeam','').strip()
    if not home or not away: flags.append('MISSING_TEAM_NAME')
    if not extra and values.get('Div')!=entry['division']: flags.append('DIVISION_CONFLICT')
    source_season=values.get('Season','').strip() if extra else entry['season']
    try:
        if extra and not re.fullmatch(r'\d{4}(/\d{4})?',source_season): raise ValueError('Invalid season')
        year=int(source_season[:4]) if extra else season_year(source_season)
        if extra and '/' in source_season and int(source_season[5:])!=year+1: raise ValueError('Nonconsecutive season')
        # Wide envelope retains the delayed 2019/20 season; semantic deviations are flagged.
        if day and not f'{year}-01-01' <= day <= f'{year+1}-12-31': flags.append('SEASON_DATE_CONFLICT')
    except ValueError: year=None;flags.append('INVALID_SEASON')
    result=None
    try:
        h,a=(values.get(k,'').strip() for k in (('HG','AG') if extra else ('FTHG','FTAG')))
        if not re.fullmatch(r'\d+',h) or not re.fullmatch(r'\d+',a): raise ValueError()
        h,a=int(h),int(a)
        label='H' if h>a else 'A' if a>h else 'D'
        if values.get('Res' if extra else 'FTR')!=label: flags.append('CONFLICTING_SOURCE_RESULT')
        else: result=dict(home=h,away=a,label={'H':'HOME','D':'DRAW','A':'AWAY'}[label])
    except ValueError: flags.append('MISSING_OR_INVALID_RESULT')
    return dict(source='Football-Data.co.uk',source_file=entry['path'],source_row=record['source_row'],
        source_match_id=f"{entry['path']}:{record['source_row']}",source_row_sha256=sha(json.dumps(values,sort_keys=True).encode()),
        division=entry['division'], country=entry['country'], season=source_season, season_start_year=year,
        source_league=values.get('League'),source_country=values.get('Country'),
        source_date=day,source_date_original=values.get('Date'),source_time=values.get('Time') or None,
        source_timezone=None,source_kickoff_at=None,home_original=home,away_original=away,
        result_target_only=result,source_flags=sorted(set(flags)),
        observations=normalize_markets(values,specs,day))
