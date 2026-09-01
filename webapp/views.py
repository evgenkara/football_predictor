from django.shortcuts import render


def app_shell(request):
    """Render the database-free shell; browser modules load REST data."""
    return render(request, "webapp/app.html")


def match_detail_shell(request, match_id):
    """Render an ORM-free placeholder for the future browser detail screen."""
    return render(
        request,
        "webapp/match_detail_placeholder.html",
        {"match_id": match_id},
    )
