from django.db.models import Exists, F, OuterRef, Q

from football.models import ExternalMatchId
from provider_data.models import ProviderMatchLink


def admitted_observations(queryset):
    """Return observations backed by exact provider-native identity evidence."""
    verified_link = ProviderMatchLink.objects.filter(
        provider_id=OuterRef("provider_id"),
        match_id=OuterRef("match_id"),
        external_match_id=OuterRef("external_match_id"),
        is_safe=True,
        is_verified=True,
    )
    canonical_api_link = ExternalMatchId.objects.filter(
        provider="api_football",
        match_id=OuterRef("match_id"),
        external_id=OuterRef("external_match_id"),
    )
    return queryset.filter(
        snapshot__provider_id=F("provider_id"),
        snapshot__external_match_id=F("external_match_id"),
    ).filter(
        Exists(verified_link)
        | (Q(provider__slug="api_football") & Exists(canonical_api_link))
    )
