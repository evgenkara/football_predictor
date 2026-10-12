"""Offline identity reconciliation. Fuzzy candidates never establish identity."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from difflib import SequenceMatcher
import re
import unicodedata

ACCEPTED = {'MATCH_EXACT','MATCH_VERIFIED_ALIAS'}


def name_key(name):
    text=''.join(c for c in unicodedata.normalize('NFKD',name or '').casefold() if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[^\w\s]',' ',text).split())


class Matcher:
    def __init__(self, identities, competitions, aliases):
        self.competitions=competitions;self.aliases=aliases
        self.days=defaultdict(list)
        self.rows=sorted(identities,key=lambda r:(r['match_id'],r['external_id']))
        self.duplicates=Counter(r['match_id'] for r in self.rows)
        for r in self.rows:
            league=r.get('match__raw_data__api_football__league') or {}
            day=r['match__start_timestamp'][:10]
            self.days[(str(league.get('id')),day)].append(r)

    def match(self, row):
        mapping=self.competitions.get(row['division'])
        result=dict(method='MATCH_NOT_FOUND',accepted=False,internal_match_id=None,api_football_fixture_id=None,
                    candidate_count=0,candidates=[],post_event_identity_check=False,reason='NO_COMPETITION_MAPPING')
        if row['source_flags']:
            result.update(method='MATCH_CONFLICT',reason='SOURCE_QUALITY_CONFLICT');return result
        if not mapping or not row['source_date']: return result
        if (row.get('source_country') and row['source_country'].strip()!=mapping['country']
                or mapping.get('allowed_source_leagues') and (row.get('source_league') or '').strip() not in mapping['allowed_source_leagues']):
            result.update(method='MATCH_CONFLICT',reason='SOURCE_COMPETITION_CONFLICT');return result
        candidates=self.days.get((str(mapping['provider_league_id']),row['source_date']),[])
        result['candidate_count']=len(candidates)
        matched=[]
        def team_match(side, candidate):
            source=name_key(row[side+'_original'])
            teams=candidate.get('match__raw_data__api_football__teams') or {}
            provider=teams.get(side) or {}
            if source in {name_key(candidate['match__'+side+'_team__name']),name_key(provider.get('name'))}:
                return 'EXACT'
            alias=self.aliases.get(row['country'],{}).get(source)
            if alias and str(provider.get('id'))==str(alias['provider_team_id']): return 'ALIAS'
            return None
        for candidate in candidates:
            h,a=team_match('home',candidate),team_match('away',candidate)
            if h and a: matched.append((candidate,'MATCH_VERIFIED_ALIAS' if 'ALIAS' in (h,a) else 'MATCH_EXACT'))
        if len(matched)>1:
            result.update(method='MATCH_AMBIGUOUS',reason='MULTIPLE_IDENTITY_CANDIDATES',candidates=[c['match_id'] for c,_ in matched]);return result
        if not matched:
            # Adjacent dates are review-only: no unsupported timezone conversion.
            pool=list(candidates)
            for delta in (-1,1):
                day=(datetime.fromisoformat(row['source_date'])+timedelta(days=delta)).date().isoformat()
                pool.extend(self.days.get((str(mapping['provider_league_id']),day),[]))
            suggestions=[]
            for c in pool:
                scores=[SequenceMatcher(None,name_key(row[side+'_original']),name_key(c['match__'+side+'_team__name'])).ratio() for side in ('home','away')]
                if min(scores)>=.45:
                    suggestions.append(dict(match_id=c['match_id'],home=c['match__home_team__name'],away=c['match__away_team__name'],date=c['match__start_timestamp'],similarity=min(scores)))
            result.update(reason='NO_UNIQUE_EXACT_OR_VERIFIED_ALIAS',candidates=sorted(suggestions,key=lambda c:(-c['similarity'],c['match_id']))[:5]);return result
        c,method=matched[0]
        league=c.get('match__raw_data__api_football__league') or {}
        fixture=c.get('match__raw_data__api_football__fixture') or {}
        score=c.get('match__raw_data__api_football__score') or {}
        goals=c.get('match__raw_data__api_football__goals') or {}
        source_result=row['result_target_only'] or {}
        reasons=[]
        if self.duplicates[c['match_id']]!=1: reasons.append('MULTIPLE_PROVIDER_IDENTITIES')
        if str(fixture.get('id'))!=str(c['external_id']): reasons.append('RAW_FIXTURE_ID_CONFLICT')
        if fixture.get('date')!=c['match__start_timestamp']: reasons.append('RAW_KICKOFF_CONFLICT')
        if c['match__tournament_id']!=mapping['internal_tournament_id'] or league.get('country')!=mapping['country']:
            reasons.append('COMPETITION_COUNTRY_CONFLICT')
        if league.get('season')!=row['season_start_year']: reasons.append('SEASON_CONFLICT')
        if c['match__status']!='finished' or fixture.get('status',{}).get('short')!='FT' or fixture.get('status',{}).get('elapsed')!=90: reasons.append('NON_FT_OUTCOME')
        if any(v is not None for part in ('extratime','penalty') for v in (score.get(part) or {}).values()): reasons.append('NON_FT_OUTCOME')
        teams=c.get('match__raw_data__api_football__teams') or {}
        if any(not (teams.get(side) or {}).get('id') for side in ('home','away')): reasons.append('MISSING_PROVIDER_TEAM_IDENTITY')
        for side in ('home','away'):
            expected=source_result.get(side)
            if type(expected) is not int or expected<0 or any(type(v) is not int or v!=expected for v in (c['match__'+side+'_score'],goals.get(side),(score.get('fulltime') or {}).get(side))):
                reasons.append('RESULT_CONFLICT')
        if reasons:
            result.update(method='MATCH_CONFLICT',reason=','.join(sorted(set(reasons))),candidates=[c['match_id']],post_event_identity_check=True);return result
        result.update(method=method,accepted=True,internal_match_id=c['match_id'],api_football_fixture_id=c['external_id'],
                      candidate_count=len(candidates),candidates=[c['match_id']],post_event_identity_check=True,
                      reason='UNIQUE_COMPETITION_DATE_TEAM_IDENTITY_AND_AGREEING_FT_RESULT',
                      canonical_kickoff=c['match__start_timestamp'],internal_season_id=c['match__season_id'],
                      source_date_is_coarse_evidence=True,source_time_used_for_acceptance=False)
        return result
