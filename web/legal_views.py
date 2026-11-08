from __future__ import annotations

import os

from django.http import HttpResponseGone
from django.shortcuts import redirect, render


def _legal_context():
    return {
        "privacy_email": os.getenv(
            "MAGICSCORE_PRIVACY_EMAIL",
            "support@magicscore.pro",
        ).strip(),
    }


def pricing_page(request):
    # Old indexed URLs stay usable without offering a new purchase.
    return redirect("web:account" if request.user.is_authenticated else "web:account-register")


def refund_policy(request):
    return render(request, "web/refunds.html", _legal_context())


def privacy_policy(request):
    return render(
        request,
        "web/privacy.html",
        _legal_context(),
    )


def cookie_policy(request):
    return render(
        request,
        "web/cookies.html",
        _legal_context(),
    )



def policy_page(request):
    return render(
        request,
        "web/policy.html",
        _legal_context(),
    )


def terms_page(request):
    return render(
        request,
        "web/terms.html",
        _legal_context(),
    )


def legacy_content_gone(request):
    response = HttpResponseGone(
        "This content is no longer available.",
        content_type="text/plain; charset=utf-8",
    )

    response["X-Robots-Tag"] = (
        "noindex, nofollow"
    )

    response["Cache-Control"] = (
        "public, max-age=86400"
    )

    return response
