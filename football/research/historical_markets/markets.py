"""Strict field-family isolation; qualities are retained, never corrected from outcomes."""
from collections import Counter
from decimal import Decimal, InvalidOperation
import math

PINNACLE_CUTOFF='2025-07-23'
PINNACLE_WARNING='SOURCE_QUALITY_WARNING_PINNACLE_STALE_PERIOD'


def normalize_markets(values, specs, source_date):
    observations=[]
    for spec in specs:
        fields={c:values.get(c,'') for c in spec['columns']}
        if not any(str(v).strip() for v in fields.values()): continue
        flags=[]; odds=[]; complete=True
        for v in fields.values():
            if v is None or not str(v).strip():
                flags.append('INCOMPLETE_MARKET');complete=False;continue
            try:
                number=float(Decimal(str(v).strip()))
                if not math.isfinite(number) or number<=1: raise ValueError()
                odds.append(number)
            except (ValueError,InvalidOperation,OverflowError): flags.append('MALFORMED_ODDS');complete=False
        if spec['name']=='Pinnacle' and (source_date is None or source_date>=PINNACLE_CUTOFF):
            flags.append(PINNACLE_WARNING if source_date else 'PINNACLE_WARNING_DATE_UNKNOWN')
        if spec['temporal_class']=='UNKNOWN_HISTORICAL_TIMING': flags.append('UNKNOWN_TIMING')
        handicap=None
        if spec['market']=='ASIAN_HANDICAP':
            try:
                handicap=float(Decimal(str(values.get(spec['handicap_column'],''))))
                if not math.isfinite(handicap) or abs(handicap)>10 or handicap*4!=round(handicap*4): raise ValueError()
            except (ValueError,InvalidOperation,OverflowError): flags.append('MISSING_OR_INVALID_HANDICAP');complete=False
        raw=fair=None;overround=None
        if complete:
            raw=[1/o for o in odds];total=sum(raw);overround=total-1
            if overround<0: flags.append('UNDERROUND')
            if overround>.5: flags.append('EXTREME_OVERROUND')
            if max(odds)>1000: flags.append('EXTREME_ODDS')
            # AH includes pushes/quarter settlements: do not claim binary outcome probabilities.
            if spec['market']!='ASIAN_HANDICAP': fair=[p/total for p in raw]
        observations.append(dict(**spec,source_columns=fields,decimal_odds=odds if complete else None,
            captured_at=None,source_capture_timestamp=None,handicap_home=handicap,
            complete=complete,quality_flags=sorted(set(flags)),clean=complete and not flags,
            implied=raw,fair=fair,overround=overround))
    duplicate_families=Counter((o['name'],o['market'],o['temporal_class']) for o in observations)
    for o in observations:
        if duplicate_families[(o['name'],o['market'],o['temporal_class'])]>1:
            o['quality_flags']=sorted(set(o['quality_flags']+['DUPLICATE_BOOKMAKER_FAMILY']))
            o['clean']=False
    return observations


def market_features(observation):
    """Allowlist for later research; no match/outcome/matching evidence can enter."""
    if not observation['clean']: raise ValueError('Quality-flagged market is not feature eligible')
    keys=('identity','identity_kind','market','temporal_class','decimal_odds','handicap_home','implied','fair','overround','captured_at')
    return {k:observation[k] for k in keys}
