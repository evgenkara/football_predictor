"""No shared HTTP cache may serve a PRO-visibility dependent response."""
from django.conf import settings
from django.utils.cache import patch_vary_headers


class ProAnalyticsPrivateCacheMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if not settings.MAGICSCORE_PRO_ANALYTICS_V2_ENABLED:
            return response
        content_type = response.get("Content-Type", "").split(";", 1)[0]
        if content_type in {"text/html", "application/json"}:
            response["Cache-Control"] = "private, no-store"
            patch_vary_headers(response, ("Cookie", "Authorization"))
        return response
