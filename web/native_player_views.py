"""Public API-Football-native player page. No cross-provider entity joins."""
from django.http import Http404
from django.shortcuts import render

from web.services.native_player_sections import player_profile


def native_player_detail(request, player_id):
    profile = player_profile(player_id)
    if profile is None:
        raise Http404("Player profile not available")
    return render(request, "web/native_player_detail.html", profile)
