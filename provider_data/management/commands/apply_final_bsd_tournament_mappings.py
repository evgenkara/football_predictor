"""User-confirmed native BSD/API league mappings; country and archive guarded.

MX Clausura is a phase of Liga MX, not a separate canonical tournament.
Store this scoped relationship in evidence without asserting a second
one-to-one verified tournament link.
"""
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from football.models import ExternalTournamentId, Tournament
from provider_data.archive_models import ProviderArchiveEntityObservation
from provider_data.models import Provider, ProviderEntityLink

PAIRINGS = (
    ("20", "262", "Mexico", "Liga MX", "phase", "Clausura"),
    ("48", "511", "Tunisia", "Cup", "tournament", ""),
    ("72", "254", "USA", "NWSL Women", "tournament", ""),
)


def native_archive_proof(api):
    found = set()
    qs = ProviderArchiveEntityObservation.objects.filter(
        provider=api, receipt__endpoint="/leagues", receipt__http_status=200
    ).values_list("data", flat=True)
    for data in qs.iterator(chunk_size=1000):
        if not isinstance(data, dict):
            continue
        league, country = data.get("league"), data.get("country")
        if isinstance(league, dict) and isinstance(country, dict):
            name, c = league.get("name"), country.get("name")
            if name and c and league.get("id") is not None:
                found.add((str(league["id"]), str(c), str(name)))
    return found


def prepare():
    bsd = Provider.objects.get(slug="bsd_football")
    api = Provider.objects.get(slug="api_football")
    ct = ContentType.objects.get_for_model(Tournament)
    native = native_archive_proof(api)
    out = []
    for sid, nid, country, name, kind, phase in PAIRINGS:
        if (nid, country, name) not in native:
            raise CommandError(f"Missing native API proof for BSD={sid} API={nid}")
        target = ExternalTournamentId.objects.filter(
            provider="api_football", external_id=nid
        ).values_list("tournament_id", flat=True).first()
        if not target:
            raise CommandError(f"Missing canonical API tournament for {nid}")
        row = ProviderEntityLink.objects.get(
            provider=bsd, entity_type="tournament", external_id=sid
        )
        evidence = row.evidence if isinstance(row.evidence, dict) else {}
        observed = evidence.get("country_name") or evidence.get("country")
        if isinstance(observed, dict):
            observed = observed.get("name")
        if observed != country:
            raise CommandError(f"Country mismatch BSD={sid}: {observed} != {country}")
        if row.decision in ("rejected", "ambiguous"):
            raise CommandError(f"Blocked identity BSD={sid}")
        if row.is_verified:
            if row.canonical_content_type_id != ct.pk or row.canonical_object_id != target:
                raise CommandError(f"Existing verified claim disagrees for BSD={sid}")
            continue
        if row.canonical_object_id is not None and (
            row.canonical_content_type_id != ct.pk or row.canonical_object_id != target
        ):
            raise CommandError(f"Existing native canonical preclaim disagrees for BSD={sid}")
        if kind == "tournament" and ProviderEntityLink.objects.filter(
            provider=bsd, entity_type="tournament", is_verified=True,
            decision="accepted", canonical_content_type=ct,
            canonical_object_id=target
        ).exclude(pk=row.pk).exists():
            raise CommandError(f"Another BSD tournament already owns API={nid}")
        out.append((row.pk, sid, nid, country, name, target, kind, phase))
    return out


class Command(BaseCommand):
    help = "Apply 3 explicitly identified native tournament/phase mappings (local only)"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--expected-ids", default="")

    def handle(self, *args, **opts):
        ready = prepare()
        ids = ",".join(sid for _, sid, *_ in ready) or "NONE"
        for _, sid, nid, country, name, target, kind, phase in ready:
            self.stdout.write(
                f"BSD={sid} API={nid} COUNTRY={country} NAME={name} "
                f"CANONICAL={target} RELATION={kind} PHASE={phase or '-'}"
            )
        self.stdout.write(f"READY_IDS={ids}")
        if not opts["apply"]:
            self.stdout.write("MODE=PREVIEW HTTP=0 DB_WRITES=0 VPS=UNTOUCHED")
            return
        if ids != opts["expected_ids"] or ids == "NONE":
            raise CommandError("Preview identity set changed or empty")
        bsd = Provider.objects.get(slug="bsd_football")
        ct = ContentType.objects.get_for_model(Tournament)
        with transaction.atomic():
            Provider.objects.select_for_update().get(pk=bsd.pk)
            if prepare() != ready:
                raise CommandError("Identity data changed while applying")
            for pk, sid, nid, country, name, target, kind, phase in ready:
                row = ProviderEntityLink.objects.select_for_update().get(pk=pk)
                if row.is_verified:
                    raise CommandError("Concurrent identity modification")
                evidence = dict(row.evidence or {})
                evidence["native_api_tournament_relation"] = {
                    "api_football_id": nid,
                    "api_football_name": name,
                    "country": country,
                    "kind": kind,
                    "phase": phase,
                    "source": "user_confirmed_against_local_api_archive",
                }
                row.evidence = evidence
                if kind == "tournament":
                    row.canonical_content_type = ct
                    row.canonical_object_id = target
                    row.decision = "accepted"
                    row.resolution_method = "provider_id"
                    row.confidence = 1.0
                    row.is_verified = True
                row.save()
        self.stdout.write(
            "APPLIED_NATIVE_RELATIONS=" + str(len(ready)) +
            " HTTP=0 VPS=UNTOUCHED"
        )
