from django.shortcuts import render


def app_shell(request):
    """Render the database-free shell; browser modules load REST data."""
    return render(request, "webapp/app.html")
