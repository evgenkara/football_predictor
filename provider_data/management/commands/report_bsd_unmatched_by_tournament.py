"""List unresolved BSD clubs grouped by verified *official* tournament.

Entire BSD archived match membership, across all seasons. A club can occur
in several competitions. No quota, no database mutation, no VPS.
"""
from collections import defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from football.models import Tournament, Team
from provider_data.models import Provider, ProviderEntityLink
from provider_data.management.commands.link_bsd_clubs_core_alias import is_friendly

def grouped_unresolved(tournaments, memberships, team_rows, verified):
    result=defaultdict(set)
    for ev in memberships:
        if not isinstance(ev,dict):continue
        league=str(ev.get("league_id") or "")
        if league not in tournaments:continue
        for field in ("home_team_id","away_team_id"):
            sid=str(ev.get(field) or "")
            if sid in team_rows and sid not in verified:
                result[league].add(sid)
    return result

class Command(BaseCommand):
    help="Show every unmatched BSD club grouped by official matched tournament"

    def add_arguments(self,p):
        p.add_argument("--output",default="",help="Optional UTF-8 TSV file")
    def handle(self,*args,**opts):
        bsd=Provider.objects.get(slug="bsd_football")
        tct=ContentType.objects.get_for_model(Tournament)
        ct=ContentType.objects.get_for_model(Team)
        tournaments={str(sid):(tid,name) for sid,tid,name in
            ProviderEntityLink.objects.filter(provider=bsd,
                entity_type="tournament",is_verified=True,
                decision="accepted",canonical_content_type=tct
            ).values_list("external_id","canonical_object_id","external_name")
            if not is_friendly(name)}
        teams={str(sid):name for sid,name in ProviderEntityLink.objects.filter(
            provider=bsd,entity_type="team"
        ).values_list("external_id","external_name").iterator(chunk_size=3000)}
        verified=set(str(x) for x in ProviderEntityLink.objects.filter(
            provider=bsd,entity_type="team",is_verified=True,
            decision="accepted",canonical_content_type=ct
        ).values_list("external_id",flat=True))
        source=ProviderEntityLink.objects.filter(
            provider=bsd,entity_type="match"
        ).values_list("evidence",flat=True).iterator(chunk_size=5000)
        groups=grouped_unresolved(tournaments,source,teams,verified)
        distinct=set().union(*groups.values()) if groups else set()
        lines=["BSD_TOURNAMENT_ID\tTOURNAMENT\tBSD_CLUB_ID\tBSD_CLUB_NAME"]
        for sid,(tid,name) in sorted(tournaments.items(),
                key=lambda item:(item[1][1].casefold(),item[0])):
            missing=groups.get(sid,set())
            self.stdout.write("TOURNAMENT="+name+" BSD_ID="+sid+
                " MISSING="+str(len(missing)))
            for club in sorted(missing,key=lambda x:(teams[x].casefold(),x)):
                self.stdout.write("  BSD="+club+" | "+teams[club])
                lines.append("\t".join((sid,name,club,teams[club])))
        missing_without_official=set(teams)-verified-distinct
        self.stdout.write("OFFICIAL_TOURNAMENTS="+str(len(tournaments))+
            " DISTINCT_UNRESOLVED_OFFICIAL="+str(len(distinct))+
            " UNRESOLVED_WITHOUT_OFFICIAL_MEMBERSHIP="+str(len(missing_without_official))+
            " UNRESOLVED_TOTAL="+str(len(set(teams)-verified)))
        if opts["output"]:
            with open(opts["output"],"w",encoding="utf-8") as out:
                out.write("\n".join(lines)+"\n")
            self.stdout.write("TSV="+opts["output"])
        self.stdout.write("HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
