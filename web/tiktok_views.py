from django.http import HttpResponse
from django.views.decorators.http import require_http_methods


@require_http_methods(["GET", "HEAD"])
def tiktok_oauth_callback(request):
    """
    Public callback endpoint reserved for TikTok for Business OAuth.

    Token exchange is intentionally not implemented yet.
    Authorization parameters must never be reflected into the response.
    """
    response = HttpResponse(
        "Magicscore TikTok authorization endpoint is available.",
        content_type="text/plain; charset=utf-8",
    )
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response
