"""Deterministic local build, source audit, identity audit, and market descriptions."""
from collections import Counter, defaultdict
from contextlib import contextmanager
import gzip
import io
import json
from pathlib import Path
from statistics import mean, median
import subprocess

from . import POLICY_VERSION, COHORT_TYPE
from .source import sha, write_json
from .schemas import read_csv, parse_date
from .normalize import normalize_row
from .matching import Matcher, name_key, ACCEPTED
from .markets import normalize_markets

METHODS=('MATCH_EXACT','MATCH_VERIFIED_ALIAS','MATCH_UNIQUE_HIGH_CONFIDENCE','MATCH_AMBIGUOUS','MATCH_NOT_FOUND','MATCH_CONFLICT')


@contextmanager
def json_lines(path):
    # gzip header time/name are fixed, allowing byte-identical replay.
    with Path(path).open('wb') as raw:
        with gzip.GzipFile(fileobj=raw, mode='wb', filename='', mtime=0, compresslevel=6) as zipped:
            with io.TextIOWrapper(zipped, encoding='utf-8', newline='\n') as f:
                yield lambda row:f.write(json.dumps(row,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n')


def inventory(root, entries):
    files=[];schemas={};data={};errors=[]
    for entry in entries:
        path=root/entry['path']
        if not path.exists():
            errors.append(dict(path=entry['path'],reason='NOT_DOWNLOADED'));continue
        meta=json.loads(path.with_suffix(path.suffix+'.metadata.json').read_text())
        if sha(path.read_bytes())!=meta['sha256']: raise ValueError('Source checksum mismatch: '+entry['path'])
        try: records,info=read_csv(path,entry['season'],entry['schema_family']=='EXTRA_LEAGUE_CSV')
        except (ValueError,UnicodeError) as exc:
            errors.append(dict(path=entry['path'],reason=str(exc)));continue
        dates=[]
        for r in records:
            try:dates.append(parse_date(r['values'].get('Date','')))
            except ValueError:pass
        fp=info['schema_fingerprint']; interpretation=info['interpretation_sha256']
        schemas[interpretation]={k:v for k,v in info.items() if k not in ('row_count','blank_rows','encoding')}
        files.append(dict(**entry,**{k:meta[k] for k in ('url','retrieved_at','bytes','sha256','last_modified','etag')},
                          row_count=len(records),first_date=min(dates) if dates else None,last_date=max(dates) if dates else None,
                          schema_fingerprint=fp,interpretation_sha256=interpretation,blank_rows=info['blank_rows'],
                          file_flags=info['file_flags'],encoding=info['encoding']))
        # Store lightweight identities now; odds are processed one file at a time later.
        data[entry['path']]=[normalize_row(r,entry,[]) for r in records]
    return files,schemas,data,errors


def counts(counter):
    total=sum(counter.values()); matched=sum(counter[k] for k in ACCEPTED)
    return dict(total=total,matched=matched,match_rate=matched/total if total else None,
                **{k:counter[k] for k in METHODS})


def verify_notes(root):
    notes_sha=sha((Path(root)/'notes.txt').read_bytes())
    policy=json.loads((Path(__file__).parent/'source_policy.json').read_text())
    if notes_sha!=policy['notes_sha256']:
        raise ValueError('Official Notes changed: review schema policy before import')
    return notes_sha


def build(root, identities_path, output, only_files=None, report_only=False, progress=lambda s:None):
    root,identities_path,output=map(Path,(root,identities_path,output))
    if output.exists() and not report_only: raise ValueError('Output freeze exists; use new directory or --report-only')
    base=Path(__file__).parent
    competitions=json.loads((base/'competition_map.json').read_text())
    aliases=json.loads((base/'team_aliases.json').read_text())
    discovered=json.loads((root/'discovery.json').read_text())
    entries=[dict(e,country=competitions[e['division']]['country']) for e in discovered['files'] if not only_files or e['path'] in only_files]
    if only_files and set(only_files)-{e['path'] for e in entries}: raise ValueError('Requested file absent from official discovery')
    notes_sha=verify_notes(root)
    progress('Inventory and schema validation')
    files,schemas,data,errors=inventory(root,entries)
    progress(f'Inventoried {len(files)} files; matching identities')
    identity_meta_path=identities_path.with_suffix('.metadata.json')
    identity_meta=json.loads(identity_meta_path.read_text())
    identity_hash=sha(identities_path.read_bytes())
    if identity_hash!=identity_meta['sha256']: raise ValueError('Identity freeze checksum mismatch')
    matcher=Matcher((json.loads(line) for line in identities_path.open()),competitions,aliases)
    duplicate_keys=Counter((r['division'],r['source_date'],name_key(r['home_original']),name_key(r['away_original'])) for rs in data.values() for r in rs)
    duplicate_raw=Counter(r['source_row_sha256'] for rs in data.values() for r in rs)
    reverse=Counter()
    for rows in data.values():
        for row in rows:
            key=(row['division'],row['source_date'],name_key(row['home_original']),name_key(row['away_original']))
            if duplicate_keys[key]>1:
                row['source_flags'].append('DUPLICATE_SOURCE_ROW' if duplicate_raw[row['source_row_sha256']]>1 else 'CONFLICTING_SOURCE_IDENTITY_ROWS')
            row['matching']=matcher.match(row)
            if row['matching']['accepted']:reverse[row['matching']['internal_match_id']]+=1
    for rows in data.values():
        for row in rows:
            m=row['matching']
            if m['accepted'] and reverse[m['internal_match_id']]>1:
                m.update(method='MATCH_CONFLICT',accepted=False,reason='MULTIPLE_SOURCE_ROWS_FOR_INTERNAL_MATCH',
                         internal_match_id=None,api_football_fixture_id=None)
    progress('Identity matching complete; normalizing markets')
    summary=Counter();by=defaultdict(lambda:defaultdict(Counter));quality=Counter();market_quality=Counter()
    clean_by_market=defaultdict(set);complete_by_market=defaultdict(set);clean_by_timing=defaultdict(set)
    clean_books=Counter();clean_book_matches=defaultdict(set);market_counts=Counter();temporal_counts=Counter()
    overround=defaultdict(list);samples=defaultdict(list);season_mappings=defaultdict(lambda:Counter())
    accepted_ids=set();clean_ids=set();dates=[];matched_leagues=set();matched_seasons=set()
    candidate_rows=0;candidate_pairs=0; paired=Counter(); movements=defaultdict(list)
    conflict_reasons=Counter(); file_market_inventory={};matched_market_quality=Counter()
    unknown_columns=Counter();schema_families=Counter()
    for f in files:
        si=schemas[f['interpretation_sha256']]
        unknown_columns.update(si['unmapped_columns']);schema_families[si['schema_family']]+=1
    provenance=[json.loads(p.read_text()) for p in sorted(root.glob('*.metadata.json'))]
    file_lookup={f['path']:f for f in files}
    if not report_only: output.mkdir(parents=True)
    from contextlib import ExitStack
    with ExitStack() as stack:
        emit_match=(lambda r:None) if report_only else stack.enter_context(json_lines(output/'matching_audit.jsonl.gz'))
        emit_cohort=(lambda r:None) if report_only else stack.enter_context(json_lines(output/'cohort.jsonl.gz'))
        for index,path in enumerate(sorted(data),1):
            if index%50==0: progress(f'Normalized {index}/{len(data)} files')
            info=file_lookup[path]; specs=schemas[info['interpretation_sha256']]['market_specs']
            file_market_inventory[path]=Counter()
            records,_=read_csv(root/path,info['season'],info['schema_family']=='EXTRA_LEAGUE_CSV')
            assert len(records)==len(data[path])
            for row,rec in zip(data[path],records):
                m=row['matching']; method=m['method'];summary[method]+=1
                row['source_file_sha256']=info['sha256']
                if method=='MATCH_CONFLICT': conflict_reasons.update(m['reason'].split(','))
                candidate_rows+=m['candidate_count']>0;candidate_pairs+=m['candidate_count']
                for dimension,key in [('season',row['season']),('country',row['country']),('division',row['division']),
                                      ('competition',row['division']+':'+competitions[row['division']]['provider_name'])]:
                    by[dimension][str(key)][method]+=1
                for side in ('home','away'):by['team'][row['country']+':'+row[side+'_original']][method]+=1
                quality.update(row['source_flags'])
                observations=normalize_markets(rec['values'],specs,row['source_date'])
                for timing in {o['temporal_class'] for o in observations}:by['temporal_class'][timing][method]+=1
                for o in observations:
                    market_quality.update(o['quality_flags'])
                    prefix=o['market']+'|'+o['temporal_class']+'|'+o['identity']
                    file_market_inventory[path][prefix+'|OBSERVED']+=1
                    file_market_inventory[path][prefix+'|COMPLETE']+=o['complete']
                    file_market_inventory[path][prefix+'|CLEAN']+=o['clean']
                    if m['accepted']:matched_market_quality.update(o['quality_flags'])
                audit_row={k:v for k,v in row.items() if k!='observations'}
                emit_match(audit_row)
                sample=dict(source_match_id=row['source_match_id'],source_file=path,source_row=row['source_row'],
                    source_date=row['source_date'],source_home=row['home_original'],source_away=row['away_original'],
                    result_target_only=row['result_target_only'],source_flags=row['source_flags'],matching=m)
                samples[method].append((sha(row['source_match_id'].encode()),sample))
                samples[method]=sorted(samples[method],key=lambda x:x[0])[:20]
                if not m['accepted']:continue
                mid=m['internal_match_id'];accepted_ids.add(mid);dates.append(row['source_date'])
                matched_leagues.add(row['division']);matched_seasons.add(row['season'])
                season_mappings[row['division']+':'+row['season']][str(m['internal_season_id'])]+=1
                clean={}
                for o in observations:
                    if o['complete']:complete_by_market[o['market']].add(mid)
                    if not o['clean']:continue
                    key=o['market']+'|'+o['temporal_class']+'|'+o['identity_kind']
                    market_counts[key]+=1;clean_by_market[key].add(mid)
                    clean_by_timing[o['temporal_class']].add(mid)
                    clean_books[o['name']+'|'+o['identity_kind']]+=1
                    clean_book_matches[o['name']+'|'+o['identity_kind']].add(mid)
                    temporal_counts[o['temporal_class']]+=1
                    if o['market']=='1X2':
                        overround[o['temporal_class']+'|'+o['identity_kind']].append(o['overround'])
                        if o['identity_kind']=='BOOKMAKER':clean_ids.add(mid)
                        clean[(o['identity'],o['temporal_class'])]=o
                for (bid,timing),o in clean.items():
                    if timing not in ('EARLY_COLLECTED','PRE_CLOSING') or (bid,'CLOSING') not in clean:continue
                    close=clean[(bid,'CLOSING')]
                    key=bid+'|'+timing+'->CLOSING';paired[key]+=1
                    movements[key].append(sum(abs(a-b) for a,b in zip(o['fair'],close['fair']))/len(o['fair']))
                emit_cohort(dict(cohort_type=COHORT_TYPE,**audit_row,observations=observations))
    report=dict(policy_version=POLICY_VERSION,cohort_type=COHORT_TYPE,source='Football-Data.co.uk',
        source_documentation=provenance,notes_sha256=notes_sha,
        git_commit=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        implementation_sha256=sha(b''.join(p.read_bytes() for p in sorted(base.glob('*')) if p.is_file())),
        identity_source=dict(path=str(identities_path),sha256=identity_hash,rows=identity_meta['rows'],retrieved_at=identity_meta['retrieved_at']),
        source_inventory_sha256=sha(json.dumps(files,sort_keys=True,separators=(',',':')).encode()),
        working_tree_dirty=bool(subprocess.check_output(['git','status','--porcelain'],text=True).strip()),
        source_files_discovered=len(discovered['files']),source_files_processed=len(files),source_errors=errors,
        source_rows=sum(f['row_count'] for f in files),schemas=len(schemas),
        header_schemas=len({f['schema_fingerprint'] for f in files}),schema_families=dict(schema_families),
        unmapped_columns_file_counts=dict(unknown_columns),matching_conflict_reasons=dict(conflict_reasons),
        source_date_range=[min(f['first_date'] for f in files if f['first_date']),max(f['last_date'] for f in files if f['last_date'])] if files else [],
        countries=sorted({f['country'] for f in files}),divisions=sorted({f['division'] for f in files}),
        european_seasons=sorted({f['season'] for f in files if f['season']!='MULTI_SEASON'}),
        matching=counts(summary),source_rows_with_canonical_date_candidates=candidate_rows,candidate_pairs=candidate_pairs,
        distinct_accepted_matches=len(accepted_ids),clean_1x2_bookmaker_matches=len(clean_ids),
        matching_by={dim:{key:counts(c) for key,c in sorted(groups.items())} for dim,groups in by.items() if dim!='team'},
        source_quality=dict(quality),market_quality_all_source=dict(market_quality),market_quality_matched=dict(matched_market_quality),
        complete_matched_market_matches={k:len(v) for k,v in sorted(complete_by_market.items())},
        clean_market_coverage={k:dict(matches=len(v),observations=market_counts[k]) for k,v in sorted(clean_by_market.items())},
        clean_temporal_coverage={k:dict(matches=len(v),observations=temporal_counts[k]) for k,v in sorted(clean_by_timing.items())},
        bookmaker_coverage={k:dict(matches=len(clean_book_matches[k]),observations=n) for k,n in sorted(clean_books.items())},
        matched_date_range=[min(dates),max(dates)] if dates else [],matched_divisions=sorted(matched_leagues),matched_seasons=sorted(matched_seasons),
        overround_1x2={k:dict(count=len(v),mean=mean(v),median=median(v),min=min(v),max=max(v)) for k,v in sorted(overround.items())},
        paired_movement={k:dict(paired_matches=n,mean_absolute_component_probability_change=mean(movements[k])) for k,n in sorted(paired.items())},
        matching_samples={method:[s for _,s in samples[method]] for method in METHODS},
        invariants=dict(no_fabricated_capture_timestamps=True,no_prospective_writes=True,no_models=True,no_splits=True,no_database_writes=True),
        readiness='PENDING_MANUAL_SAMPLE_REVIEW',artifacts={})
    assert sum(report['matching'][k] for k in METHODS)==report['source_rows']
    assert report['matching']['matched']==len(accepted_ids)
    if not report_only:
        write_json(output/'inventory.json',dict(files=files,schemas=schemas,errors=errors))
        write_json(output/'market_inventory_by_file.json',{k:dict(v) for k,v in file_market_inventory.items()})
        write_json(output/'matching_by_team.json',{key:counts(c) for key,c in sorted(by['team'].items())})
        write_json(output/'season_mapping_audit.json',{k:dict(v) for k,v in sorted(season_mappings.items())})
        for p in sorted(output.iterdir()):report['artifacts'][p.name]=dict(path=str(p),bytes=p.stat().st_size,sha256=sha(p.read_bytes()))
        write_json(output/'manifest.json',report)
    return report
