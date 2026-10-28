"""Unified offline source identity ledger over existing canonical records.

No new tables or provider calls. Country remains a native country fact because
football has no canonical Country model. Never treat same name as identity.
"""
from collections import Counter, defaultdict
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from football.models import Team, Tournament, Season, Match
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink

KINDS = ("tournament", "season", "team", "match", "player")
MODELS = {"tournament": Tournament, "season": Season,
          "team": Team, "match": Match}


def reconcile_claims(rows):
    """Generic provider native ID ownership, including reverse collision evidence.

    rows: (provider, kind, external_id, canonical_id, verified, decision).
    No cross-provider uniqueness required: BSD and API-Football should share
    the same canonical object; within a provider a canonical object can have
    no competing verified native IDs for the same entity type.
    """
    native, reverse = defaultdict(set), defaultdict(set)
    states = Counter()
    for provider, kind, ext, canonical, verified, decision in rows:
        states[(kind, "observed")] += 1
        if not (verified and decision == "accepted" and canonical is not None):
            states[(kind, "unverified")] += 1
            continue
        native[(provider, kind, ext)].add(canonical)
        reverse[(provider, kind, canonical)].add(ext)
        states[(kind, "verified")] += 1
    conflicts = []
    for key, owners in native.items():
        if len(owners) > 1:
            conflicts.append(("native", key, sorted(owners)))
    for key, external in reverse.items():
        if len(external) > 1:
            conflicts.append(("reverse", key, sorted(external)))
    return states, conflicts


class Command(BaseCommand):
    help = "Entire BSD/API-Football canonical registry, conflict and coverage reconciliation; read-only"

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0,
                            help="0 scans all existing provider links")
        parser.add_argument("--strict", action="store_true",
                            help="nonzero exit when a verified identity conflict exists")

    def handle(self, *args, **opts):
        limit = opts["limit"]
        if limit < 0:
            raise CommandError("limit must be >=0")
        providers = list(Provider.objects.filter(
            slug__in=("bsd_football", "api_football")
        ).values_list("pk", "slug"))
        ids = {pk:name for pk,name in providers}
        qs = ProviderEntityLink.objects.filter(
            provider_id__in=ids,
            entity_type__in=KINDS,
        ).order_by("pk").values_list(
            "provider_id", "entity_type", "external_id",
            "canonical_content_type_id", "canonical_object_id",
            "is_verified", "decision"
        )
        expected_ct = {kind:ContentType.objects.get_for_model(model).pk
                       for kind,model in MODELS.items()}
        records = []
        wrong_types = Counter()
        for pid, kind, eid, ct, cid, verified, decision in qs.iterator(chunk_size=3000):
            if limit and len(records) >= limit:
                break
            if kind in expected_ct and cid is not None and ct != expected_ct[kind]:
                wrong_types[kind] += 1
            records.append((ids[pid],kind,str(eid),cid if ct == expected_ct.get(kind) else None,
                            verified and (kind not in expected_ct or ct == expected_ct[kind]),decision))
        states, conflicts = reconcile_claims(records)
        bsd_id = next((pk for pk,slug in providers if slug == "bsd_football"),None)
        match_stats = Counter()
        if bsd_id is not None:
            for safe, verified in ProviderMatchLink.objects.filter(
                provider_id=bsd_id
            ).values_list("is_safe","is_verified").iterator(chunk_size=3000):
                match_stats["all"] += 1
                if safe and verified:
                    match_stats["verified_safe"] += 1
        for kind in KINDS:
            self.stdout.write("REGISTRY kind=%s observed=%d verified=%d unresolved=%d wrong_canonical_type=%d" % (
                kind, states[(kind,"observed")], states[(kind,"verified")],
                states[(kind,"unverified")], wrong_types[kind]))
        self.stdout.write("REGISTRY_COUNTRY=SOURCE_NATIVE_ONLY NO_CANONICAL_COUNTRY_MODEL")
        self.stdout.write("REGISTRY_MATCH_LINKS="+repr(dict(match_stats)))
        self.stdout.write("REGISTRY_CONFLICTS=%d" % len(conflicts))
        for collision in conflicts[:20]:
            self.stdout.write("CONFLICT "+repr(collision))
        self.stdout.write("HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
        if opts["strict"] and (conflicts or wrong_types):
            raise CommandError("Verified registry conflicts detected; no writes")
