"""Recover BSD club IDs via independently unique *whole fixture* identities.

Unlike one-anchor algorithms, requires ZERO previously verified club IDs:
same verified competition, same kickoff (<= 2 min), same final score, unique
canonical fixture, reciprocal one-to-one fixture match; then requires at least
THREE separate uniquely identified matches supporting a club and at least
TWO distinct BSD opponents. Existing verified club identities are constraints,
not training labels. Uses only local stored records; NO provider HTTP.
"""
from collections import Counter, defaultdict
from datetime import timezone
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import Match, Team, Tournament, ExternalTeamId, ExternalMatchId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt
from provider_data.services.bsd_team_first_identity import category_conflict

FINAL={"finished","ft","afterpenalties","afterextratime"}
MAX_DRIFT_SECONDS=120
MIN_FIXTURES=3
MIN_OPPONENTS=2


def matching_fixture(league, when, score, index, known_home=None, known_away=None):
    """Return canonical candidate only if unique within 120 seconds."""
    timestamp=when.timestamp()
    minute=int(timestamp//60)
    found=[]
    for bucket in range(minute-3,minute+4):
        for mid,dt,h,a in index.get((league,bucket,*score),()):
            if abs(timestamp-dt)>MAX_DRIFT_SECONDS:continue
            if known_home is not None and h!=known_home:continue
            if known_away is not None and a!=known_away:continue
            found.append((mid,h,a))
    return found[0] if len(found)==1 else None


def infer_teams(proofs, fixed, eligible, blocked=None):
    """Mutually unique target, >=3 independent matches and >=2 opponents."""
    blocked=blocked or set()
    claims={}
    details={}
    for sid,targets in proofs.items():
        if sid in fixed or sid in blocked:continue
        if len(targets)!=1:continue
        cid,events=next(iter(targets.items()))
        if cid not in eligible or cid in fixed.values():continue
        unique_matches={mid for mid,opp in events}
        unique_opponents={opp for mid,opp in events if opp}
        if len(unique_matches)<MIN_FIXTURES or len(unique_opponents)<MIN_OPPONENTS:
            continue
        claims[sid]=cid
        details[sid]=(len(unique_matches),len(unique_opponents))
    reverse=Counter(claims.values())
    return {sid:(cid,details[sid]) for sid,cid in claims.items()
            if reverse[cid]==1}


def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    ct=ContentType.objects.get_for_model(Team)
    mct=ContentType.objects.get_for_model(Match)
    tournaments=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",is_verified=True,
        decision="accepted",canonical_content_type=tct
    ).values_list("external_id","canonical_object_id"))
    team_rows={r.external_id:r for r in ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team").iterator(chunk_size=3000)}
    fixed={sid:r.canonical_object_id for sid,r in team_rows.items()
        if r.is_verified and r.decision=="accepted" and
        r.canonical_content_type_id==ct.pk}
    api={r.team_id:r.team for r in ExternalTeamId.objects.filter(
        provider="api_football").select_related("team").iterator(chunk_size=3000)}
    # Only API-native canonical matches may independently prove a BSD ID.
    # A canonical match created from BSD itself would be circular evidence.
    api_match_ids=set(ExternalMatchId.objects.filter(
        provider="api_football").values_list("match_id",flat=True))
    # Minimal in-memory index, one pass through canonical match catalogue.
    index=defaultdict(list)
    for mid,tid,h,a,dt,hs,aws in Match.objects.filter(
        tournament_id__in=set(tournaments.values())).values_list(
        "pk","tournament_id","home_team_id","away_team_id",
        "start_timestamp","home_score","away_score"
    ).iterator(chunk_size=5000):
        if mid not in api_match_ids or dt is None or hs is None or aws is None:
            continue
        try:score=(int(hs),int(aws))
        except (ValueError,TypeError):continue
        index[(tid,int(dt.timestamp()//60),*score)].append(
            (mid,dt.timestamp(),h,a))

    # Do not infer from a fixture that the existing ledger already assigns
    # to another canonical match. A verified fixture stays immutable.
    verified_fixtures=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match",is_verified=True,decision="accepted",
        canonical_content_type=mct
    ).values_list("external_id","canonical_object_id"))
    match_links=dict(ProviderMatchLink.objects.filter(
        provider=bsd).values_list("external_match_id","match_id"))
    claimed_targets=defaultdict(set)
    for ext,canonical in verified_fixtures.items():
        claimed_targets[canonical].add(str(ext))
    for ext,canonical in ProviderMatchLink.objects.filter(
        provider=bsd,is_verified=True,is_safe=True
    ).values_list("external_match_id","match_id").iterator(chunk_size=5000):
        claimed_targets[canonical].add(str(ext))

    source_candidates=[]
    stats=Counter()
    qs=ProviderEntityLink.objects.filter(provider=bsd,
        entity_type="match").values_list("external_id","evidence",
        "canonical_object_id","canonical_content_type_id","is_verified")
    for sid,ev,claim,ctype,is_verified in qs.iterator(chunk_size=5000):
        stats["scanned"]+=1
        if not isinstance(ev,dict):continue
        league=tournaments.get(str(ev.get("league_id") or ""))
        if league is None:continue
        if str(ev.get("status") or "").lower() not in FINAL:continue
        bh=str(ev.get("home_team_id") or "")
        ba=str(ev.get("away_team_id") or "")
        if not bh or not ba or bh==ba or bh not in team_rows or ba not in team_rows:
            continue
        # Only matches involving at least one unresolved BSD team matter.
        if bh in fixed and ba in fixed:continue
        sh,sa=ev.get("home_score"),ev.get("away_score")
        if not (str(sh).isdigit() and str(sa).isdigit()):continue
        when=parse_dt(ev.get("kickoff"))
        if when is None:continue
        target=matching_fixture(league,when,(int(sh),int(sa)),index,
            fixed.get(bh),fixed.get(ba))
        if target is None:
            stats["no_unique_fixture"]+=1
            continue
        mid,h,a=target
        if claimed_targets.get(mid,set())-{str(sid)}:
            stats["already_owned_fixture"]+=1
            continue
        if (claim is not None and (ctype!=mct.pk or claim!=mid)):
            stats["preclaim_conflict"]+=1
            continue
        if sid in verified_fixtures and verified_fixtures[sid]!=mid:
            stats["verified_fixture_conflict"]+=1
            continue
        if sid in match_links and match_links[sid]!=mid:
            stats["specialized_fixture_conflict"]+=1
            continue
        source_candidates.append((str(sid),mid,bh,ba,h,a))

    # Reciprocal uniqueness matters as much as source-side uniqueness.
    reverse=Counter(candidate[1] for candidate in source_candidates)
    proofs=defaultdict(lambda:defaultdict(set))
    for sid,mid,bh,ba,h,a in source_candidates:
        if reverse[mid]!=1:
            stats["reverse_fixture_collision"]+=1
            continue
        if bh not in fixed and h in api:
            proofs[bh][h].add((sid,ba))
        if ba not in fixed and a in api:
            proofs[ba][a].add((sid,bh))
        stats["unique_fixture_proofs"]+=1

    proposed=infer_teams(proofs,fixed,set(api))
    ready=[]
    for sid,(cid,(matches,opponents)) in proposed.items():
        row=team_rows[sid]
        if row.is_verified or row.decision in ("rejected","ambiguous"):continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id!=ct.pk or row.canonical_object_id!=cid):
            stats["preclaim_team_conflict"]+=1
            continue
        if category_conflict(row.external_name,"",api[cid]):
            stats["team_category_conflict"]+=1
            continue
        ready.append((row.pk,sid,cid,matches,opponents))
    ready.sort()
    stats["api_native_match_ids"]=len(api_match_ids)
    stats["source_clubs_with_candidate_proofs"]=len(proofs)
    stats["multiple_target_clubs"]=sum(len(x)>1 for x in proofs.values())
    stats["eligible_clubs"]=len(proposed)
    stats["ready"]=len(ready)
    stats["verified_before"]=len(fixed)
    return ready,dict(stats)


class Command(BaseCommand):
    help="Recover unmapped BSD clubs via >=3 globally unique time+score matched fixtures"
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)
    def handle(self,*args,**opts):
        ready,stats=plan()
        self.stdout.write("FIXTURE_GRAPH_CLUBS "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not opts["apply"]:
            for pk,sid,cid,matches,opponents in ready[:20]:
                self.stdout.write("CANDIDATE BSD="+sid+" canonical="+str(cid)
                    +" fixtures="+str(matches)+" opponents="+str(opponents))
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_count"]!=len(ready) or not ready:
            raise CommandError("Exact nonempty preview count required")
        bsd=Provider.objects.get(slug="bsd_football")
        ct=ContentType.objects.get_for_model(Team)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=plan()
            if fresh!=ready:
                raise CommandError("Source candidates changed")
            owned=set(ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="team",decision="accepted",
                is_verified=True,canonical_content_type=ct
            ).values_list("canonical_object_id",flat=True))
            for pk,sid,cid,matches,opponents in ready:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if cid in owned or row.is_verified or row.decision in (
                    "rejected","ambiguous"):
                    raise CommandError("Ownership changed")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=ct.pk or
                    row.canonical_object_id!=cid):
                    raise CommandError("Preclaim conflict")
                row.canonical_content_type=ct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=0.99
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"fixture_graph_three_unique_timed_ft_scores_v1",
                    "fixture_proofs":matches,"distinct_opponents":opponents}
                row.save()
                owned.add(cid)
        self.stdout.write("NEW_CLUBS="+str(len(ready))+
                          " HTTP=0 VPS=UNTOUCHED")
