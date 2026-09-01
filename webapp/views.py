from django.shortcuts import render


def app_shell(request):
    """Render the database-free shell; browser modules load REST data."""
    return render(request, "webapp/app.html")


def match_detail(request, match_id):
    """Render an ORM-free detail shell with the canonical route identifier."""
    return render(
        request,
        "webapp/match_detail.html",
        {"match_id": match_id},
    )
