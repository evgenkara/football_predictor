"""Emit actual VPS club-page registration state (read-only, no provider HTTP).

Use with the *deployed* manage.py shell:
    python -B manage.py shell < scripts/export_web_roster_state.py

The single prefix allows the caller to discard Django shell's welcome banner.
"""
import json
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from football.models import Match, Team
from web.services.team_center import (
    _pfl_registered_squad, _bsd_registered_squad,
    _official_registered_squad, team_url,
)

now = timezone.now()
start, end = now - timedelta(days=90), now + timedelta(days=45)
active_ids = set()
for home, away in Match.objects.filter(
    start_timestamp__gte=start,
    start_timestamp__lte=end,
).values_list("home_team_id", "away_team_id").iterator(chunk_size=1000):
    active_ids.add(home)
    active_ids.add(away)

rows = []
registered_count = 0
for team in Team.objects.order_by("pk").iterator(chunk_size=250):
    roster = _pfl_registered_squad(team)
    source = "pfl_official" if roster else ""
    if not roster:
        roster = _bsd_registered_squad(team)
        source = "bsd_football" if roster else ""
    if not roster:
        roster = _official_registered_squad(team)
        source = "api_football" if roster else ""
    registered_count += bool(roster)
    rows.append({
        "id": team.pk,
        "name": team.name,
        "url": team_url(team),
        "active": team.pk in active_ids,
        "registered_count": len(roster),
        "registered_source": source,
    })

print("MAGICSCORE_SITE_ROSTER_JSON=" + json.dumps({
    "generated_at": now.isoformat(),
    "teams": rows,
    "total": len(rows),
    "registered": registered_count,
}, ensure_ascii=False, separators=(",", ":")))
