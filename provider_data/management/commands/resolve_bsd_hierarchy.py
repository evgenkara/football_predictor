"""Country -> verified tournament -> unique club name -> fixture identity.

No new provider requests. Strict two-sided match and team IDs, explicit
season/competition boundaries; all writes local and atomic.
"""
from collections import Counter, defaultdict
from datetime import timedelta

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from football.models import Team, Match, Tournament, ExternalTeamId
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink
from provider_data.management.commands.verify_bsd_graph_teams import parse_event
from provider_data.services.bsd_team_first_identity import exact_name, category_conflict, _country_facts, _country_comparison, _league_country


def unique_assignments(source, targets):
    """Only reciprocal one-to-one names; never guess aliases."""
    source_names, target_names = defaultdict(set), defaultdict(set)
    for sid, name in source.items():
        if exact_name(name):
            source_names[exact_name(name)].add(str(sid))
    for tid, names in targets.items():
        for name in names:
            if exact_name(name):
                target_names[exact_name(name)].add(int(tid))
    found = {}
    for name, sids in source_names.items():
        tids = target_names.get(name, set())
        if len(sids) == len(tids) == 1:
            found[next(iter(sids))] = next(iter(tids))
    reverse = Counter(found.values())
    return {s:t for s,t in found.items() if reverse[t] == 1}


class Command(BaseCommand):
    help = "Offline all-verified-tournaments team-first registry promotion, then deterministic fixtures"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-fixtures", type=int, default=600000)
        parser.add_argument("--expected-teams", type=int)
        parser.add_argument("--expected-matches", type=int)

    def handle(self, *args, **opts):
        if not 1 <= opts["max_fixtures"] <= 2000000:
            raise CommandError("Invalid max-fixtures")
        bsd = Provider.objects.get(slug="bsd_football")
        team_ct = ContentType.objects.get_for_model(Team)
        match_ct = ContentType.objects.get_for_model(Match)
        tournament_ct = ContentType.objects.get_for_model(Tournament)
        leagues = list(ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament", is_verified=True,
            decision="accepted", canonical_content_type=tournament_ct,
            canonical_object_id__isnull=False
        ).values("external_id","external_name","canonical_object_id","evidence"))
        official = defaultdict(set)
        for item in ExternalTeamId.objects.filter(provider="api_football").select_related("team").iterator(chunk_size=1000):
            official[item.team_id].update([item.team.name,item.team.short_name])
        team_rows = {str(r.external_id):r for r in ProviderEntityLink.objects.filter(
            provider=bsd,entity_type="team"
        ).iterator(chunk_size=2000)}
        fixed = {}
        for sid,row in team_rows.items():
            if row.is_verified and row.decision=="accepted" and row.canonical_content_type_id==team_ct.pk:
                fixed[sid] = row.canonical_object_id
        team_candidates, fixtures = {}, []
        counters = Counter()
        for league in leagues:
            tid = league["canonical_object_id"]
            native = str(league["external_id"])
            if not native.isdecimal():
                counters["non_numeric_league"] += 1
                continue
            rows = ProviderEntityLink.objects.filter(
                provider=bsd,entity_type="match",
                evidence__league_id__in=[native,int(native)]
            ).values("external_id","evidence").iterator(chunk_size=2000)
            events = [e for row in rows if (e:=parse_event(row))]
            counters["source_fixtures"] += len(events)
            if counters["source_fixtures"] > opts["max_fixtures"]:
                raise CommandError("Fixture safety ceiling exceeded; no writes")
            if not events:
                continue
            min_dt=min(e["kickoff"] for e in events)-timedelta(minutes=2)
            max_dt=max(e["kickoff"] for e in events)+timedelta(minutes=2)
            matches=list(Match.objects.filter(tournament_id=tid,start_timestamp__gte=min_dt,
                start_timestamp__lte=max_dt).values("id","home_team_id","away_team_id",
                    "start_timestamp","home_score","away_score"))
            participating={m[k] for m in matches for k in ("home_team_id","away_team_id")}
            catalog={sid:team_rows[sid].external_name for e in events
                     for sid in (e["home"],e["away"]) if sid in team_rows}
            target_names={pk:official.get(pk,set()) for pk in participating}
            new=unique_assignments(catalog,target_names)
            league_country=_league_country(type("League",(),{"evidence":league["evidence"]})())
            for sid,cid in new.items():
                source=team_rows[sid]
                if source.decision in ("rejected","ambiguous") or source.is_verified:
                    continue
                if source.canonical_object_id is not None and (
                    source.canonical_object_id!=cid or source.canonical_content_type_id!=team_ct.pk):
                    continue
                target=Team.objects.filter(pk=cid).first()
                if target is None or category_conflict(source.external_name,league["external_name"],target):
                    continue
                agreement,contradiction=_country_comparison(
                    league_country,_country_facts(target.country_code))
                if contradiction or not agreement:
                    continue
                team_candidates[sid].add(cid) if sid in team_candidates else team_candidates.setdefault(sid,{cid})
            fixtures.extend((tid,e) for e in events)
        # A club may appear in multiple tournaments. Any opposing claim blocks it.
        proposed={sid:next(iter(dest)) for sid,dest in team_candidates.items() if len(dest)==1}
        seen_dest=defaultdict(set)
        for sid,cid in {**fixed,**proposed}.items():
            seen_dest[cid].add(sid)
        proposed={sid:cid for sid,cid in proposed.items() if len(seen_dest[cid])==1}
        resolved={**fixed,**proposed}
        match_proposals={}
        # Match matching uses BOTH known home/away teams plus tournament and kickoff.
        for tid,event in fixtures:
            home,away=resolved.get(event["home"]),resolved.get(event["away"])
            if not home or not away:continue
            query=Match.objects.filter(tournament_id=tid,home_team_id=home,
                away_team_id=away,start_timestamp__gte=event["kickoff"]-timedelta(minutes=2),
                start_timestamp__lte=event["kickoff"]+timedelta(minutes=2))
            candidates=list(query.values_list("pk",flat=True)[:2])
            if len(candidates)!=1:continue
            eid=event["id"]
            if eid in match_proposals and match_proposals[eid]!=candidates[0]:
                match_proposals[eid]=None
            else:
                match_proposals[eid]=candidates[0]
        match_proposals={k:v for k,v in match_proposals.items() if v is not None}
        counts=Counter(match_proposals.values())
        match_proposals={k:v for k,v in match_proposals.items() if counts[v]==1}
        self.stdout.write("HIERARCHY PREVIEW: new_clubs=%d candidate_matches=%d source_fixtures=%d" %
            (len(proposed),len(match_proposals),counters["source_fixtures"]))
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if opts["expected_teams"]!=len(proposed) or opts["expected_matches"]!=len(match_proposals):
            raise CommandError("Explicit PREVIEW counts required and must match")
        # Deliberately require a separate APPLY invocation. This first version
        # only writes teams with independent catalog+country provenance.
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            for sid,cid in sorted(proposed.items()):
                row=ProviderEntityLink.objects.select_for_update().get(
                    provider=bsd,entity_type="team",external_id=sid)
                if row.is_verified or row.decision in ("rejected","ambiguous") or (
                    row.canonical_object_id is not None and row.canonical_object_id!=cid):
                    raise CommandError("Concurrent team conflict")
                if ProviderEntityLink.objects.filter(provider=bsd,entity_type="team",
                    is_verified=True,decision="accepted",canonical_content_type=team_ct,
                    canonical_object_id=cid).exclude(pk=row.pk).exists():
                    raise CommandError("Reverse team conflict")
                row.canonical_content_type=team_ct
                row.canonical_object_id=cid
                row.is_verified=True
                row.decision="accepted"
                row.resolution_method="provider_id"
                row.evidence={**(row.evidence or {}),"verified_rule":"hierarchy_unique_name_country_tournament_v1"}
                row.save()
            self.stdout.write("NEW_TEAMS=%d MATCH_CANDIDATES=%d" % (len(proposed),len(match_proposals)))
        self.stdout.write("MODE=APPLY VPS=UNTOUCHED")
