"""Promote already-verified native match IDs into the general identity registry.

Only copies proven ProviderMatchLink mappings. Does not infer match identity.
Transactional, idempotent, conflict-conservative and provider HTTP free.
"""
from collections import Counter
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from football.models import Match
from provider_data.models import Provider, ProviderEntityLink, ProviderMatchLink


def classify_existing(row, target, ct_id):
    """Pure fail-closed link status for reuse before and after lock."""
    if row is None:
        return "missing"
    if row.decision in ("rejected", "ambiguous"):
        return "conflict"
    if row.canonical_object_id is not None and (
        row.canonical_object_id != target or
        row.canonical_content_type_id != ct_id
    ):
        return "conflict"
    if row.is_verified:
        if (row.decision == "accepted" and
            row.canonical_content_type_id == ct_id and
            row.canonical_object_id == target):
            return "already"
        return "conflict"
    return "ready"


def reconcile_verified_matches(*, apply=False):
    bsd = Provider.objects.get(slug="bsd_football")
    ct = ContentType.objects.get_for_model(Match)
    counts = Counter()
    with transaction.atomic():
        if apply:
            Provider.objects.select_for_update().get(pk=bsd.pk)
        qs = ProviderMatchLink.objects.filter(
            provider=bsd, is_safe=True, is_verified=True
        ).order_by("pk").values("pk", "external_match_id", "match_id", "evidence")
        for proof in qs.iterator(chunk_size=500):
            eid, target = str(proof["external_match_id"]), proof["match_id"]
            if not eid or not target:
                counts["missing_identity"] += 1
                continue
            row = ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="match", external_id=eid
            ).first()
            if row is None:
                counts["missing_entity_link"] += 1
                continue
            if row.decision in ("rejected", "ambiguous") or (
                row.canonical_object_id is not None and (
                    row.canonical_object_id != target or
                    row.canonical_content_type_id != ct.pk
                )
            ):
                counts["conflicts"] += 1
                continue
            if row.is_verified:
                if (row.decision == "accepted" and
                    row.canonical_content_type_id == ct.pk and
                    row.canonical_object_id == target):
                    counts["already_verified"] += 1
                else:
                    counts["conflicts"] += 1
                continue
            if ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="match", is_verified=True,
                decision="accepted", canonical_content_type=ct,
                canonical_object_id=target,
            ).exclude(pk=row.pk).exists():
                counts["reverse_conflicts"] += 1
                continue
            if not apply:
                counts["ready"] += 1
                continue
            row = ProviderEntityLink.objects.select_for_update().get(pk=row.pk)
            if row.is_verified or row.decision in ("rejected", "ambiguous") or (
                row.canonical_object_id is not None and (
                    row.canonical_object_id != target or
                    row.canonical_content_type_id != ct.pk
                )
            ):
                raise CommandError("Identity changed under lock; atomic rollback")
            if ProviderEntityLink.objects.filter(
                provider=bsd, entity_type="match", is_verified=True,
                decision="accepted", canonical_content_type=ct,
                canonical_object_id=target,
            ).exclude(pk=row.pk).exists():
                raise CommandError("Reverse identity changed; atomic rollback")
            row.canonical_content_type = ct
            row.canonical_object_id = target
            row.decision = "accepted"
            row.resolution_method = "provider_id"
            row.is_verified = True
            row.confidence = 1.0
            row.evidence = {**(row.evidence or {}),
                "verified_rule": "bsd_specialized_match_link_v1",
                "verified_match_link_pk": proof["pk"],
                "verified_match_id": target}
            row.save(update_fields=[
                "canonical_content_type", "canonical_object_id",
                "decision", "resolution_method", "is_verified",
                "confidence", "evidence", "updated_at"])
            counts["linked"] += 1
    return dict(counts)


class Command(BaseCommand):
    help = "Bring verified BSD fixture identities into canonical ProviderEntityLink"

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        counts = reconcile_verified_matches(apply=opts["apply"])
        self.stdout.write("BSD MATCH REGISTRY: " + repr(counts))
        self.stdout.write("MODE=%s HTTP=0 VPS=UNTOUCHED" %
                          ("APPLY" if opts["apply"] else "PREVIEW"))
