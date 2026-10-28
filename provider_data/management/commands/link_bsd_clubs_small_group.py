"""Resolve 1..4 missing clubs by same-season reciprocal fixture elimination.

BSD/API participation sets must have the same remaining cardinality, and
candidate assignments must be supported by independently matched fixture
evidence, never names or season-only absence. No external HTTP.
"""
from collections import defaultdict, Counter
from datetime import timedelta
from itertools import permutations
import re
import unicodedata
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament, Season, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.services.bsd_team_first_identity import category_conflict

def select_permutation(bids, aids, scores, min_proofs=1):
    """Return only the permutation with fully evidenced, uniquely maximal edges."""
    if not bids or len(bids)!=len(aids) or len(bids)>4:return {}
    valid=[]
    for permutation in permutations(sorted(aids)):
        pairs=dict(zip(sorted(bids),permutation))
        if all(scores.get((b,a),0)>=min_proofs for b,a in pairs.items()):
            valid.append(pairs)
            if len(valid)>1:return {}
    return valid[0] if len(valid)==1 else {}

def normalized(name):
    value=unicodedata.normalize("NFKD",name or "")
    value="".join(ch for ch in value if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+","",value.casefold())

def resolve_roster_only(bids,aids,bsd_names,api_names,known_count):
    """Unique same-season remaining participants; forbid single-fixture guesses.

    One club: >= 8 already matched members, and near-complete sides.
    Two to four: unique exact normalized name bijection only.
    """
    if not bids or len(bids)!=len(aids) or len(bids)>4:return {}
    if len(bids)==1:
        if known_count<8:return {}
        return {next(iter(bids)):next(iter(aids))}
    proposed={}
    for b in bids:
        key=normalized(bsd_names.get(b,""))
        if not key or len(key)<4:return {}
        possible=[a for a in aids if normalized(api_names.get(a,""))==key]
        if len(possible)!=1:return {}
        proposed[b]=possible[0]
    return proposed if len(set(proposed.values()))==len(bids) else {}

def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    sct=ContentType.objects.get_for_model(Season)
    ct=ContentType.objects.get_for_model(Team)
    lg=dict(ProviderEntityLink.objects.filter(provider=bsd,entity_type="tournament",
        is_verified=True,decision="accepted",canonical_content_type=tct
        ).values_list("external_id","canonical_object_id"))
    seasons=dict(ProviderEntityLink.objects.filter(provider=bsd,entity_type="season",
        is_verified=True,decision="accepted",canonical_content_type=sct
        ).values_list("external_id","canonical_object_id"))
    rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:r.canonical_object_id for sid,r in rows.items()
        if r.is_verified and r.decision=="accepted" and r.canonical_content_type_id==ct.pk}
    owned=set(fixed.values())
    api={r.team_id:r.team for r in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    # Date/score + independently verified opponent create directed edge evidence.
    api_groups=defaultdict(set)
    home=defaultdict(list);away=defaultdict(list)
    for mid,tid,season,h,a,dt,hs,aws in Match.objects.filter(
        tournament_id__in=set(lg.values())).values_list(
        "id","tournament_id","season_id","home_team_id","away_team_id",
        "start_timestamp","home_score","away_score").iterator(chunk_size=5000):
        key=(tid,season)
        api_groups[key].update((h,a))
        home[(key,h)].append((mid,a,dt,hs,aws))
        away[(key,a)].append((mid,h,dt,hs,aws))
    bsd_groups=defaultdict(set)
    proof=defaultdict(lambda:defaultdict(set))
    raw=ProviderEntityLink.objects.filter(provider=bsd,entity_type="match").values_list(
        "external_id","evidence")
    for external_id,ev in raw.iterator(chunk_size=5000):
        if not isinstance(ev,dict):continue
        league=lg.get(str(ev.get("league_id") or ""))
        season=seasons.get(str(ev.get("season_id") or ""))
        if league is None or season is None:continue
        key=(league,season)
        bh=str(ev.get("home_team_id") or ""); ba=str(ev.get("away_team_id") or "")
        if bh not in rows or ba not in rows:continue
        bsd_groups[key].update((bh,ba))
        if str(ev.get("status") or "").lower() not in ("finished","ft","afterpenalties","afterextratime"):
            continue
        sh,sa=ev.get("home_score"),ev.get("away_score")
        if not (str(sh).isdigit() and str(sa).isdigit()):continue
        dt=parse_dt(ev.get("kickoff"))
        if dt is None:continue
        fh=fixed.get(bh); fa=fixed.get(ba)
        if (fh is None)==(fa is None):continue
        sid=ba if fh is not None else bh
        fixtures=home.get((key,fh),()) if fh is not None else away.get((key,fa),())
        for mid,opposite,when,hs,aws in fixtures:
            if when is None or abs((dt-when).total_seconds())>7200:continue
            if (hs,aws)!=(int(sh),int(sa)):continue
            if opposite not in api or opposite in owned:continue
            if category_conflict(rows[sid].external_name,"",api[opposite]):continue
            proof[(key,sid)][opposite].add((str(external_id),mid))
    proposals=defaultdict(set)
    stats=Counter()
    by_size=Counter()
    skipped=Counter()
    for key,bmembers in bsd_groups.items():
        amembers=api_groups.get(key,set())
        if not amembers:
            skipped["missing_api_season"]+=1
            continue
        known={fixed[b] for b in bmembers if b in fixed}
        if not known.issubset(amembers):
            skipped["known_team_not_in_api_fixture_roster"]+=1
            continue
        unknown=sorted(bmembers-set(fixed))
        remain=amembers-known-owned
        if len(unknown)!=len(remain) or not 1<=len(unknown)<=4:
            skipped["different_remaining_roster_sizes"]+=1
            continue
        stats["eligible_groups"]+=1
        by_size[len(unknown)]+=1
        # A candidate must have an independent witness fixture against an
        # already matched opponent. Multiple candidates are resolved jointly.
        scores={(sid,cid):len({x[0] for x in proof.get((key,sid),{}).get(cid,set())})
            for sid in unknown for cid in remain}
        matches=select_permutation(unknown,remain,scores)
        if not matches:
            matches=resolve_roster_only(unknown,remain,
                {sid:rows[sid].external_name for sid in unknown},
                {cid:api[cid].name for cid in remain if cid in api},
                len(known))
            if matches:
                stats["roster_eliminations"]+=len(matches)
        if matches:
            stats["solved_groups"]+=1
            for sid,cid in matches.items():
                proposals[sid].add((cid,key))
    ready=[];reverse=Counter()
    stats["groups_with_unique_supported_assignment"]=stats["solved_groups"]
    stats["distinct_proposed_clubs"]=len(proposals)
    stats["conflicting_season_targets"]=sum(len({cid for cid,_ in ps})!=1 for ps in proposals.values())
    for sid,proposals_for_sid in proposals.items():
        targets={cid for cid,key in proposals_for_sid}
        if len(targets)!=1:continue
        cid=next(iter(targets))
        row=rows[sid]
        if row.is_verified or row.decision in ("ambiguous","rejected"):continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):continue
        ready.append((row.pk,sid,cid))
        reverse[cid]+=1
    ready=sorted(x for x in ready if reverse[x[2]]==1)
    stats["ready"]=len(ready)
    stats["one_to_four_groups"]=len(bsd_groups)
    stats["eligible_by_size"]=dict(by_size)
    stats["skipped_groups"]=dict(skipped)
    return ready,dict(stats)

class Command(BaseCommand):
    help="Resolve 1-4 residual BSD teams by season rosters and anchored fixture permutation"
    def add_arguments(self,p):
        p.add_argument("--apply",action="store_true")
        p.add_argument("--expected-count",type=int)
    def handle(self,*args,**o):
        ready,stats=plan()
        self.stdout.write("SMALL_GROUP_ELIMINATION "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not o["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if not ready or o["expected_count"]!=len(ready):
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if plan()[0]!=ready:raise CommandError("Stale candidate list")
            for pk,sid,cid in ready:
                r=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if r.is_verified or r.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent identity write")
                if ProviderEntityLink.objects.filter(provider=bsd,entity_type="team",
                    is_verified=True,decision="accepted",canonical_content_type=ct,
                    canonical_object_id=cid).exclude(pk=pk).exists():
                    raise CommandError("Canonical team already owned")
                r.canonical_content_type=ct;r.canonical_object_id=cid
                r.decision="accepted";r.is_verified=True
                r.resolution_method="provider_id";r.confidence=0.99
                r.evidence={**(r.evidence or {}),
                    "verified_rule":"same_season_small_group_permutation_anchor_fixture_v1"}
                r.save()
        self.stdout.write("NEW_CLUBS="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
