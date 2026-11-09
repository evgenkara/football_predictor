"""Read-only lazy competition browsing API."""
from django.http import Http404, JsonResponse
from django.views.decorators.http import require_GET

from web.services.competition_catalog import tournaments_in_country


@require_GET
def competition_catalog_country(request):
    country = request.GET.get("country", "")
    if not country or len(country) > 90:
        raise Http404("Unknown country")
    tournaments = tournaments_in_country(country)
    if tournaments is None:
        raise Http404("Unknown country")
    response = JsonResponse({"country": country, "tournaments": tournaments})
    response["Cache-Control"] = "private, max-age=120"
    return response
