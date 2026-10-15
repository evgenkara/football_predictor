from django.shortcuts import (
    get_object_or_404,
    redirect,
    render,
)

from football.models import Team

from web.services.team_center import (
    build_team_center,
    team_slug,
    team_url,
)


def team_detail(
    request,
    team_id,
    slug,
):
    team = get_object_or_404(
        Team,
        pk=team_id,
    )

    canonical_slug = team_slug(team)

    if slug != canonical_slug:
        return redirect(team_url(team), permanent=True)

    context = build_team_center(
        team
    )

    tab = request.GET.get(
        "tab",
        "recent",
    )

    if tab not in {
        "recent",
        "upcoming",
        "lineups",
        "details",
    }:
        tab = "recent"

    context["active_tab"] = tab
    if tab == "details":
        from web.services.native_player_sections import team_native_activity
        context["native_activity"] = team_native_activity(
            team, context["squad"], context["squad_source"],
        )

    return render(
        request,
        "web/team_detail.html",
        context,
    )
