"""Mappings transcribed from the preserved official notes.txt; unknowns stay unknown."""
from datetime import datetime
import csv
from collections import Counter
import io
import json
import re
from .source import sha

BOOKS = {'1XB':'1XBet','B365':'Bet365','BF':'Betfair','BFD':'Betfred','BMGM':'BetMGM',
         'BV':'Betvictor','BS':'Blue Square','BW':'Bet&Win','CL':'Coral','GB':'Gamebookers',
         'IW':'Interwetten','LB':'Ladbrokes','PP':'Paddy Power','PS':'Pinnacle','P':'Pinnacle',
         'SK':'Skybet','SO':'Sporting Odds','SB':'Sportingbet','SJ':'Stan James','SY':'Stanleybet',
         'VC':'VC Bet','WH':'William Hill','BFE':'Betfair Exchange',
         'BbMx':'Betbrain maximum','BbAv':'Betbrain average','Max':'Market maximum','Avg':'Market average'}
AGGREGATES = {'BbMx','BbAv','Max','Avg'}
RESULTS = set('Div Country League Season Date Time HomeTeam AwayTeam Home Away FTHG FTAG FTR HG AG Res HTHG HTAG HTR'.split())
STATS = set('Attendance Referee HS AS HST AST HHW AHW HC AC HF AF HFKC AFKC HO AO HY AY HR AR HBP ABP'.split())
COUNTS = set('Bb1X2 BbOU BbAH'.split())
TEMPORAL_DESCRIPTIONS = {
    'EARLY_COLLECTED': 'From 2019/20 first set collected after market opening on source weekly schedule; not the initial opening quote. Exact per-row capture unavailable.',
    'PRE_CLOSING': 'Earlier-season pre-closing odds; exact per-row capture unavailable.',
    'CLOSING': 'Source-labelled closing odds, C following bookmaker/aggregate abbreviation; exact capture unavailable.',
    'UNKNOWN_HISTORICAL_TIMING': 'No documented timing assignment for this field/season.',
}


def season_year(code):
    if not re.fullmatch(r'\d{4}', code): raise ValueError('Invalid European season directory')
    first, second = int(code[:2]), int(code[2:])
    if second != (first+1)%100: raise ValueError('Nonconsecutive season directory')
    return (1900 if first>=90 else 2000)+first


def parse_date(value):
    for fmt in ('%d/%m/%Y','%d/%m/%y'):
        try: return datetime.strptime(value.strip(),fmt).date().isoformat()
        except ValueError: pass
    raise ValueError('Missing/invalid documented dd/mm/yy(yy) source date')


def specifications(headers, season, extra=False):
    output = []
    year = season_year(season) if not extra else None
    def add(prefix, suffixes, market, closing=False, line=None):
        columns = [prefix+('C' if closing else '')+s for s in suffixes]
        if not any(c in headers for c in columns): return
        timing = 'CLOSING' if closing else 'EARLY_COLLECTED' if year is not None and year>=2019 else 'PRE_CLOSING'
        if extra and not closing or closing and year is not None and (year<2012 or year<2019 and prefix not in ('PS','P')):
            timing = 'UNKNOWN_HISTORICAL_TIMING'
        output.append(dict(identity=prefix, name=BOOKS[prefix],
            identity_kind='MARKET_AGGREGATE' if prefix in AGGREGATES else 'EXCHANGE' if prefix=='BFE' else 'BOOKMAKER',
            market=market, columns=columns, temporal_class=timing,
            source_temporal_description=TEMPORAL_DESCRIPTIONS[timing], handicap_column=line))
    for prefix in BOOKS:
        for closing in (False,True): add(prefix, ('H','D','A'), '1X2', closing)
    # BFE totals/AH are present recently but absent from Notes: retain as unmapped.
    for prefix in ('BbMx','BbAv','GB','B365','P','Max','Avg'):
        for closing in (False,True): add(prefix, ('>2.5','<2.5'), 'OU25', closing)
    for prefix in ('BbMx','BbAv','GB','LB','B365','P','Max','Avg'):
        for closing in (False,True):
            line = ('AHCh' if closing else 'AHh') if year is not None and year>=2019 else (
                'BbAHh' if prefix.startswith('Bb') else prefix+'AH')
            # Older P handicap lacks a documented own line; never borrow another book's.
            add(prefix, ('AHH','AHA'), 'ASIAN_HANDICAP', closing, line)
    return output


def read_csv(path, season, extra=False):
    data = path.read_bytes()
    try: text = data.decode('utf-8-sig'); encoding='utf-8-sig'
    except UnicodeDecodeError: text=data.decode('cp1252'); encoding='cp1252'
    reader = csv.reader(io.StringIO(text))
    header = next(reader, [])
    duplicates = [h for h,n in Counter(header).items() if h and n>1]
    file_flags = ['DUPLICATE_COLUMNS'] if duplicates else []
    if not {'Date', 'Home' if extra else 'HomeTeam', 'Away' if extra else 'AwayTeam'} <= set(header):
        file_flags.append('UNSUPPORTED_IDENTITY_SCHEMA')
    rows=[]; blank=0
    for number, values in enumerate(reader, 2):
        if not any(v.strip() for v in values): blank+=1; continue
        width_bad = len(values)!=len(header)
        rows.append(dict(source_row=number, values={h:v for h,v in zip(header,values) if h not in duplicates},
                         structural_flags=file_flags+(['ROW_WIDTH_MISMATCH'] if width_bad else [])))
    specs=specifications(header,season,extra)
    mapped={c for spec in specs for c in spec['columns']} | {s['handicap_column'] for s in specs if s['handicap_column']}
    interpretation=dict(columns=header,market_specs=specs,file_flags=file_flags)
    info=dict(columns=header, file_flags=file_flags, duplicate_columns=duplicates,
              interpretation_sha256=sha(json.dumps(interpretation,sort_keys=True).encode()), schema_fingerprint=sha(json.dumps(header,separators=(',',':')).encode()),
              schema_family='EXTRA_LEAGUE_CSV' if extra else 'EUROPEAN_EARLY_AND_CLOSING' if season_year(season)>=2019 else 'EUROPEAN_LEGACY',
              encoding=encoding,row_count=len(rows),blank_rows=blank,
              result_columns=sorted(set(header)&RESULTS), match_stat_columns=sorted(set(header)&STATS),
              odds_columns=sorted(set(header)&mapped), unmapped_columns=sorted(set(header)-mapped-RESULTS-STATS-COUNTS-{''}),
              odds_families=sorted({s['temporal_class'] for s in specs}),market_specs=specs)
    return rows,info
