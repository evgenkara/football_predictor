"""Link BSD fixtures from already verified teams + tournament + kickoff.

All BSD season IDs are included (no need for matched API season).
Score agreement is required when both records contain final results.
No provider HTTP, no opponent inference, no reverse-fixture guesses.
"""
from collections import Counter, defaultdict
from datetime import timedelta
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match, Team, Tournament
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.resolve_bsd_global_identity import parse_dt


def decide_fixture(source, candidates):
    """Resolve only one oriented matching fixture inside a narrow time window."""
    when=source.get("kickoff")
    if when is None:return None
    found=[]
    for match_id, dt, hs, aws in candidates:
        seconds=abs((when-dt).total_seconds())
        status=str(source.get("status") or "").lower()
        final=status in ("finished","ft","afterpenalties","afterextratime")
        # Different source timezones / date-only midnight labels.
        # Only final score-matched fixtures may use the extended window.
        if seconds>(108000 if final else 7200):continue
        sh,sa=source.get("home_score"),source.get("away_score")
        if final:
            if sh is None or sa is None or hs is None or aws is None:continue
            if str(sh)!=str(hs) or str(sa)!=str(aws):continue
        found.append((seconds,match_id))
    if len(found)!=1:return None
    return found[0][1]


def plan():
    bsd=Provider.objects.get(slug="bsd_football")
    tct=ContentType.objects.get_for_model(Tournament)
    teamct=ContentType.objects.get_for_model(Team)
    matchct=ContentType.objects.get_for_model(Match)
    leagues=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="tournament",decision="accepted",is_verified=True,
        canonical_content_type=tct).values_list("external_id","canonical_object_id"))
    teams=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="team",decision="accepted",is_verified=True,
        canonical_content_type=teamct).values_list("external_id","canonical_object_id"))
    # Index canonical fixtures once: avoids 413k independent DB queries.
    index=defaultdict(list)
    qs=Match.objects.filter(tournament_id__in=set(leagues.values())
        ).values_list("pk","tournament_id","home_team_id","away_team_id",
                      "start_timestamp","home_score","away_score")
    for mid,tid,home,away,dt,hs,aws in qs.iterator(chunk_size=5000):
        index[(tid,home,away)].append((mid,dt,hs,aws))
    fixed=dict(ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match",is_verified=True,decision="accepted",
        canonical_content_type=matchct).values_list("external_id","canonical_object_id"))
    existing_links=dict(ProviderMatchLink.objects.filter(provider=bsd
        ).values_list("external_match_id","match_id"))
    raw=ProviderEntityLink.objects.filter(
        provider=bsd,entity_type="match").values_list(
        "pk","external_id","evidence","canonical_object_id",
        "canonical_content_type_id","is_verified","decision")
    results=[]
    stats=Counter()
    for pk,sid,ev,claimed,claimed_type,verified,decision in raw.iterator(chunk_size=3000):
        stats["scanned"]+=1
        if verified:
            stats["already_verified"]+=1
            continue
        if decision in ("rejected","ambiguous") or not isinstance(ev,dict):
            stats["blocked"]+=1
            continue
        lid=str(ev.get("league_id") or "")
        h=str(ev.get("home_team_id") or "")
        a=str(ev.get("away_team_id") or "")
        if lid not in leagues or h not in teams or a not in teams or h==a:
            stats["missing_team_or_league"]+=1
            continue
        when=parse_dt(ev.get("kickoff"))
        if not when:
            stats["no_kickoff"]+=1
            continue
        source={**ev,"kickoff":when}
        tid=leagues[lid]
        cid=decide_fixture(source,index.get((tid,teams[h],teams[a]),()))
        if cid is None:
            stats["no_unique_fixture"]+=1
            continue
        if claimed is not None and (claimed!=cid or claimed_type!=matchct.pk):
            stats["preclaim_conflict"]+=1
            continue
        prev=existing_links.get(str(sid))
        if prev is not None and prev!=cid:
            stats["existing_match_link_conflict"]+=1
            continue
        results.append((pk,str(sid),cid,lid,h,a,when,
                        ev.get("home_score"),ev.get("away_score")))
    # Reverse uniqueness across all known fixed + new candidates.
    reverse=Counter(x[2] for x in results)
    fixed_targets=set(fixed.values())
    ready=[x for x in results if reverse[x[2]]==1 and x[2] not in fixed_targets]
    stats["reverse_collision"]=len(results)-len(ready)
    stats["ready"]=len(ready)
    return ready,dict(stats)


class Command(BaseCommand):
    help="Link BSD fixtures by verified club IDs + verified tournament + kickoff"
    def add_arguments(self,parser):
        parser.add_argument("--apply",action="store_true")
        parser.add_argument("--expected-count",type=int)
    def handle(self,*args,**opts):
        ready,stats=plan()
        self.stdout.write("TEAM_FIRST_MATCHES "+repr(stats))
        self.stdout.write("READY_COUNT="+str(len(ready)))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_count"]!=len(ready) or not ready:
            raise CommandError("Expected exact nonempty preview count")
        bsd=Provider.objects.get(slug="bsd_football")
        matchct=ContentType.objects.get_for_model(Match)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            fresh,_=plan()
            if fresh!=ready:raise CommandError("Candidate set changed")
            for pk,sid,cid,lid,h,a,when,hs,aws in fresh:
                row=ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified or row.decision in ("rejected","ambiguous"):
                    raise CommandError("Concurrent source conflict")
                if row.canonical_object_id is not None and (
                    row.canonical_content_type_id!=matchct.pk or row.canonical_object_id!=cid
                ):raise CommandError("Preclaim changed")
                if ProviderEntityLink.objects.filter(
                    provider=bsd,entity_type="match",decision="accepted",is_verified=True,
                    canonical_content_type=matchct,canonical_object_id=cid
                ).exclude(pk=pk).exists():
                    raise CommandError("Reverse match collision")
                link=ProviderMatchLink.objects.select_for_update().filter(
                    provider=bsd,external_match_id=sid).first()
                if link is not None and link.match_id!=cid:
                    raise CommandError("Specialized link conflict")
                row.canonical_content_type=matchct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.confidence=1.0
                row.evidence={**(row.evidence or {}),
                    "verified_rule":"two_verified_teams_league_kickoff_score_v1"}
                row.save()
                if link is None:
                    ProviderMatchLink.objects.create(
                        provider=bsd,match_id=cid,external_match_id=sid,
                        external_home_team_id=h,external_away_team_id=a,
                        external_tournament_id=lid,source_kickoff=when,
                        source_home_score=int(hs) if str(hs).isdigit() else None,
                        source_away_score=int(aws) if str(aws).isdigit() else None,
                        is_verified=True,is_safe=True,
                        evidence={"verified_rule":"two_teams_tournament_kickoff_v1"})
                elif not link.is_verified:
                    link.is_verified=True
                    link.is_safe=True
                    link.save(update_fields=["is_verified","is_safe"])
        self.stdout.write("NEW_MATCHES="+str(len(ready))+" HTTP=0 VPS=UNTOUCHED")
