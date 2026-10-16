import re

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import get_language, gettext_lazy as _

from football.models import (
    ExternalTeamId,
    Match,
    RawMatchData,
    Team,
)

from web.services.media import (
    player_photo_url, team_logo_url, official_pfl_player_photo_url,
)
from web.services.player_nationality import country_code, nationality_flag
from web.services.tournaments import tournament_presentation


FUTURE_STATUS_PRESENTATION = {
    "scheduled": ("scheduled", _("Scheduled")),
    "tbd": ("tbd", _("TBD")),
    "postponed": ("postponed", _("Postponed")),
    "suspended": ("suspended", _("Suspended")),
    "interrupted": ("interrupted", _("Interrupted")),
    "cancelled": ("cancelled", _("Cancelled")),
    "abandoned": ("abandoned", _("Abandoned")),
    "awarded": ("awarded", _("Awarded")),
    "walkover": ("walkover", _("Walkover")),
}


def _tournament_display(tournament):
    if tournament is None:
        return ""

    return tournament_presentation(
        tournament
    ).title


def team_slug(team):
    stored_slug = (team.slug or "").strip()

    # Keep the persisted public slug authoritative whenever it can
    # be represented by Django's <slug:slug> route converter.
    if re.fullmatch(r"[-a-zA-Z0-9_]+", stored_slug):
        return stored_slug

    return slugify(team.name) or f"team-{team.pk}"


def team_url(team):
    return reverse(
        "web:team-detail",
        kwargs={
            "team_id": team.pk,
            "slug": team_slug(team),
        },
    )


def team_logo(team):
    return _logo_map({team.pk}).get(team.pk)


def _logo_map(team_ids):
    teams = {
        team.pk: team
        for team in Team.objects.filter(pk__in=team_ids)
    }
    identities = {
        row.team_id: row
        for row in (
            ExternalTeamId.objects
            .filter(
                team_id__in=team_ids,
                provider="api_football",
            )
            .select_related("team")
        )
    }
    result = {}

    for team_id, team in teams.items():
        identity = identities.get(team_id)
        api_data = (team.raw_data or {}).get("api_football", {})
        external_id = (
            identity.external_id
            if identity is not None
            else api_data.get("id")
        )
        result[team_id] = team_logo_url(
            external_id,
            team_id=team_id,
            raw_logo_url=api_data.get("logo"),
            country_code=team.country_code,
            is_national=api_data.get("national") is True,
            pfl_raw_data=team.raw_data,
        )

    return result


def _raw_response(raw):
    data = raw.data if raw is not None else None
    response = data.get("response") if isinstance(data, dict) else None
    return response if isinstance(response, list) else []


def _provider_team_row(rows, team, external_id):
    for row in rows:
        if not isinstance(row, dict):
            continue
        provider_team = row.get("team") or {}
        if (
            external_id
            and provider_team.get("id") is not None
            and str(provider_team["id"]) == str(external_id)
        ):
            return row
        if (
            str(provider_team.get("name") or "").strip().casefold()
            == team.name.strip().casefold()
        ):
            return row
    return None


def _official_registered_squad(team):
    """Prefer a current weekly club roster over historical matchday lineups."""
    from datetime import datetime, timedelta
    data = (team.raw_data or {}).get("api_football_current_squad") or {}
    if not isinstance(data, dict):
        return []
    if not isinstance(data.get("players"), list):
        return []
    identity = ExternalTeamId.objects.filter(
        team=team,provider="api_football"
    ).values_list("external_id", flat=True).first()
    if str(identity or "") != str(data.get("team_api_id") or ""):
        return []
    try:
        captured = datetime.fromisoformat(data["captured_at"])
    except (ValueError, TypeError, KeyError):
        return []
    if captured.tzinfo is None or captured < timezone.now()-timedelta(days=40):
        return []
    seen = set()
    squad = []
    for p in data["players"]:
        if not isinstance(p, dict) or not p.get("id"):
            continue
        identity_key = str(p["id"])
        if identity_key in seen:
            continue
        seen.add(identity_key)
        squad.append({
            "id":p["id"],"name":str(p.get("name") or "").strip(),
            "number":p.get("number"),"position":p.get("position") or "",
            "photo":player_photo_url(p["id"],p.get("photo")),
            "nationality": country_code(p.get("nationality")) or "",
            "nationality_flag": nationality_flag(p.get("nationality")),
            "age":p.get("age"),"starts":0,
            "substitute_appearances":0,"last_role":"",
            "last_rating":None,
        })
    if len(squad)<11:
        return []
    order={"goalkeeper":0,"defender":1,"midfielder":2,"attacker":3}
    return sorted(squad,key=lambda p:(
        order.get(str(p["position"]).lower(),9),
        p["number"] is None,p["number"] if p["number"] is not None else 999,
        p["name"].casefold(),
    ))



def _delivered_api_registered_squad(team):
    """Use saved current API-Football /players/squads even without team RAW sync.

    Native team IDs must be linked by an exact ExternalTeamId. Archived
    fixture XI / season player stats are NOT treated as current registrations.
    No provider HTTP, names-based identity or database writes.
    """
    from datetime import timedelta
    from provider_data.product_models import ProviderProductEntity

    team_native_id = ExternalTeamId.objects.filter(
        team=team, provider="api_football",
    ).values_list("external_id", flat=True).first()
    if not str(team_native_id or "").isdigit():
        return []

    threshold = timezone.now() - timedelta(days=60)
    observations = (ProviderProductEntity.objects.filter(
        provider_slug="api_football", entity_type="team_squad",
        external_id=str(team_native_id), source_endpoint="/players/squads",
        observed_at__gte=threshold,
    ).order_by("-observed_at", "-source_observation_id")[:3])
    for observation in observations:
        data = observation.data
        if not isinstance(data, dict) or not isinstance(data.get("team"), dict):
            continue
        if str(data["team"].get("id") or "") != str(team_native_id):
            continue
        players = data.get("players")
        if not isinstance(players, list):
            continue
        seen, result = set(), []
        for person in players[:120]:
            if not isinstance(person, dict):
                continue
            native_id = person.get("id")
            name = str(person.get("name") or "").strip()
            if (not str(native_id or "").isdigit()
                    or int(native_id) <= 0 or not name):
                continue
            if str(native_id) in seen:
                continue
            seen.add(str(native_id))
            result.append({
                "id": native_id,
                "name": name,
                "number": person.get("number"),
                "position": person.get("position") or "",
                "photo": player_photo_url(native_id, person.get("photo")),
                "nationality": country_code(person.get("nationality")) or "",
                "nationality_flag": nationality_flag(person.get("nationality")),
                "age": person.get("age"),
                "starts": 0, "substitute_appearances": 0,
                "last_role": "", "last_rating": None,
            })
        if len(result) >= 11:
            order = {"goalkeeper": 0, "defender": 1, "midfielder": 2,
                     "attacker": 3, "forward": 3}
            return sorted(result, key=lambda p: (
                order.get(str(p["position"]).lower(), 9),
                p["number"] is None,
                p["number"] if type(p["number"]) is int else 999,
                p["name"].casefold(),
            ))
    return []


def _attach_latest_match_ratings(team, squad):
    """Historical appearance rating is distinct from season/skill ratings."""
    if not squad:
        return squad
    players={str(p["id"]):p for p in squad if p.get("id")}
    fixtures=list(Match.objects.filter(
        Q(home_team=team)|Q(away_team=team),
        start_timestamp__lte=timezone.now(),
    ).order_by("-start_timestamp").values_list("pk",flat=True)[:16])
    raws=RawMatchData.objects.filter(
        provider="api_football",data_type="players",match_id__in=fixtures,
    ).select_related("match").order_by("-match__start_timestamp","-id")
    external=ExternalTeamId.objects.filter(
        team=team,provider="api_football"
    ).values_list("external_id",flat=True).first()
    for raw in raws:
        row=_provider_team_row(_raw_response(raw),team,external)
        if not row:
            continue
        for entry in row.get("players") or []:
            info=entry.get("player") or {}
            player=players.get(str(info.get("id")))
            if player is None or player["last_rating"] is not None:
                continue
            stats=entry.get("statistics") or []
            if not stats or not isinstance(stats[0],dict):
                continue
            games=stats[0].get("games") or {}
            value=games.get("rating")
            try:
                rating=float(value)
            except (TypeError,ValueError):
                continue
            if 0<rating<=10:
                player["last_rating"]=round(rating,2)
                player["rating_match_id"]=raw.match_id
    return squad


def _bsd_registered_squad(team):
    """Show only a verified and recent current squad; old XI is fallback."""
    from datetime import datetime, timedelta
    data=(team.raw_data or {}).get("bsd_current_squad") or {}
    if not isinstance(data,dict) or not data.get("identity_verified"):
        return []
    try:
        fetched=datetime.fromisoformat(data["captured_at"])
    except (ValueError,TypeError,KeyError):
        return []
    if fetched.tzinfo is None or fetched < timezone.now()-timedelta(days=12):
        return []
    rows=data.get("players")
    if not isinstance(rows,list):
        return []
    seen=set()
    result=[]
    for item in rows:
        if not isinstance(item,dict):
            continue
        name=str(item.get("name") or "").strip()
        rid=item.get("id")
        if not name or not rid or str(rid) in seen:
            continue
        seen.add(str(rid))
        result.append({
            "id":rid,"name":name,
            "number":item.get("number"),
            "position":item.get("position") or "",
            "photo":None,  # BSD photos require independent image entitlement.
            "age":item.get("age"),
            "nationality": country_code(item.get("nationality")) or "",
            "nationality_flag": nationality_flag(item.get("nationality")),
            "starts":0,"substitute_appearances":0,"last_role":"",
            "availability":item.get("availability") or "",
            "injury_type":item.get("injury_type") or "",
        })
    return result if len(result)>=11 else []


_PFL_POSITION_CODES = {
    "воротар": "goalkeeper", "вратарь": "goalkeeper", "goalkeeper": "goalkeeper",
    "захисник": "defender", "защитник": "defender", "defender": "defender",
    "півзахисник": "midfielder", "полузащитник": "midfielder",
    "midfielder": "midfielder",
    "нападник": "forward", "нападающий": "forward",
    "forward": "forward", "attacker": "forward",
}
_PFL_POSITION_LABELS = {
    "ru": {"goalkeeper": "Вратарь", "defender": "Защитник",
           "midfielder": "Полузащитник", "forward": "Нападающий"},
    "uk": {"goalkeeper": "Воротар", "defender": "Захисник",
           "midfielder": "Півзахисник", "forward": "Нападник"},
    "en": {"goalkeeper": "Goalkeeper", "defender": "Defender",
           "midfielder": "Midfielder", "forward": "Forward"},
}


def _pfl_localized_position(value):
    """Display short universal football role codes, regardless of UI locale."""
    original = str(value or "").strip()
    key = _PFL_POSITION_CODES.get(original.casefold())
    return {
        "goalkeeper": "GK",
        "defender": "DF",
        "midfielder": "MF",
        "forward": "FW",
    }.get(key, original)


def _pfl_display_name(value):
    """Hide Ukrainian patronymics without modifying full official RAW names."""
    full = " ".join(str(value or "").split())
    parts = full.split()
    if len(parts) >= 3 and re.search(
        r"(?:ович|евич|йович|євич|івна|ївна|евна|євна|овна)$",
        parts[-1], re.IGNORECASE,
    ):
        return " ".join(parts[:-1])
    return full


def _pfl_registered_squad(team):
    """Official PFL club registration, separate from any match starting XI."""
    from datetime import datetime, timedelta
    data = (team.raw_data or {}).get("pfl_official_current_squad") or {}
    if (not isinstance(data, dict)
            or data.get("identity_verified") is not True
            or data.get("source") != "pfl.ua/team/view"
            or not str(data.get("team_external_id") or "").isdigit()):
        return []
    try:
        captured = datetime.fromisoformat(str(data["captured_at"]))
    except (TypeError, ValueError, KeyError):
        return []
    if (captured.tzinfo is None or
            not timezone.now()-timedelta(days=14) <= captured <= timezone.now()):
        return []
    rows = data.get("players")
    if not isinstance(rows, list) or not 11 <= len(rows) <= 100:
        return []
    seen = set()
    squad = []
    for row in rows:
        if not isinstance(row, dict):
            return []
        name = str(row.get("name") or "").strip()
        native_id = str(row.get("id") or "")
        if not native_id.isdigit() or not name or native_id in seen:
            return []
        seen.add(native_id)
        squad.append({
            "id": native_id,
            "name": _pfl_display_name(name),
            "number": row.get("number"),
            "position": _pfl_localized_position(row.get("position")),
            "photo": official_pfl_player_photo_url(row.get("photo")),
            "age": row.get("age"),
            "nationality": country_code(row.get("nationality")) or "",
            "nationality_flag": nationality_flag(row.get("nationality")),
            "starts": 0,
            "substitute_appearances": 0,
            "last_role": "",
            "last_rating": None,
        })
    return squad


def _build_team_squad(team, reference_match):
    pfl_squad = _pfl_registered_squad(team)
    if pfl_squad:
        return pfl_squad
    bsd_squad=_bsd_registered_squad(team)
    if bsd_squad:
        return bsd_squad
    api_squad = _official_registered_squad(team) or _delivered_api_registered_squad(team)
    if api_squad:
        return _attach_latest_match_ratings(team, api_squad)

    # Even if the last match has no canonical score (e.g. LIVE or pending
    # settlement), its verified saved XI can still populate the club page.
    identity = (
        ExternalTeamId.objects
        .filter(team=team, provider="api_football")
        .values_list("external_id", flat=True)
        .first()
    )
    from datetime import timedelta
    match_ids = list(
        Match.objects.filter(
            Q(home_team=team) | Q(away_team=team),
            start_timestamp__lte=timezone.now(),
            start_timestamp__gte=timezone.now() - timedelta(days=550),
        ).order_by("-start_timestamp").values_list("pk", flat=True)[:24]
    )
    raws = list(
        RawMatchData.objects
        .filter(
            match_id__in=match_ids,
            provider="api_football",
            data_type__in=("lineups", "players"),
        )
        .select_related("match")
        .order_by("-match__start_timestamp", "-fetched_at", "-id")
    )
    # Archived fixture lineups/player ratings are on the VPS even when the
    # narrow canonical RAW window has expired. Read exactly verified match
    # links from the product projection; never infer cross-provider IDs.
    from types import SimpleNamespace
    from provider_data.product_models import ProviderProductEntity

    populated = {
        (raw.match_id, raw.data_type)
        for raw in raws if _raw_response(raw)
    }
    archived = []
    seen_archived = set()
    for obs in (ProviderProductEntity.objects.filter(
        provider_slug="api_football",
        canonical_model="football.match", canonical_id__in=match_ids,
        entity_type__in=("match_lineups", "match_players"),
    ).order_by("-observed_at", "-source_observation_id")[:120]):
        kind = {"match_lineups": "lineups", "match_players": "players"}[obs.entity_type]
        key = (obs.canonical_id, kind)
        if key in populated or key in seen_archived:
            continue
        data = obs.data
        if (not isinstance(data, dict)
                or str(data.get("fixture_id") or "") != obs.external_id
                or not isinstance(data.get("response"), list)
                or not data["response"]):
            continue
        seen_archived.add(key)
        archived.append(SimpleNamespace(
            match_id=obs.canonical_id,
            data_type=kind,
            data={"response": data["response"]},
        ))
    raws.extend(archived)
    squad = {}

    def upsert(player, *, number=None, position=None, photo=None, role=None,
               api_identity_verified=False):
        player_id = player.get("id")
        name = str(player.get("name") or "").strip()
        if not name:
            return
        key = ("id", str(player_id)) if player_id not in (None, 0, "0") else ("name", name.casefold())
        entry = squad.setdefault(
            key,
            {
                "id": player_id,
                "name": name,
                "number": number,
                "position": position or "",
                "photo": photo,
                "nationality": country_code(player.get("nationality")) or "",
                "nationality_flag": nationality_flag(player.get("nationality")),
                "starts": 0,
                "substitute_appearances": 0,
                "last_role": role or "",
                "api_identity_verified": bool(api_identity_verified),
            },
        )
        if entry["number"] is None and number is not None:
            entry["number"] = number
        if not entry["position"] and position:
            entry["position"] = position
        if not entry["photo"] and photo:
            entry["photo"] = photo
        if not entry["nationality_flag"] and nationality_flag(player.get("nationality")):
            entry["nationality"] = country_code(player.get("nationality")) or ""
            entry["nationality_flag"] = nationality_flag(player.get("nationality"))
        if not entry["last_role"] and role:
            entry["last_role"] = role
        if api_identity_verified:
            entry["api_identity_verified"] = True
        if role == "starter":
            entry["starts"] += 1
        elif role == "substitute":
            entry["substitute_appearances"] += 1

    for raw in raws:
        team_row = _provider_team_row(_raw_response(raw), team, identity)
        if not team_row:
            continue
        # This response represents the club only if its native ID agrees with
        # the canonical ExternalTeamId. No fallback based on identical names.
        if not identity or str((team_row.get("team") or {}).get("id")) != str(identity):
            continue

        # RawMatchData here is API-Football, but require the same verified
        # native team before promoting player IDs into API-Sports image URLs.
        team_data = team_row.get("team") or {}
        photo_identity_ok = bool(
            identity and str(team_data.get("id")) == str(identity)
        )
        if raw.data_type == "lineups":
            for key, role in (("startXI", "starter"), ("substitutes", "substitute")):
                for item in team_row.get(key) or []:
                    if not isinstance(item, dict):
                        continue
                    player = item.get("player") or {}
                    upsert(
                        player,
                        number=player.get("number"),
                        position=player.get("pos"),
                        photo=player_photo_url(player.get("id"))
                        if photo_identity_ok else None,
                        role=role, api_identity_verified=photo_identity_ok,
                    )
        else:
            for item in team_row.get("players") or []:
                if not isinstance(item, dict):
                    continue
                player = item.get("player") or {}
                statistics = item.get("statistics") or []
                games = (
                    (statistics[0].get("games") or {})
                    if statistics and isinstance(statistics[0], dict)
                    else {}
                )
                upsert(
                    player,
                    number=games.get("number"),
                    position=games.get("position"),
                    photo=player_photo_url(player.get("id"), player.get("photo"))
                    if photo_identity_ok else None,
                    api_identity_verified=photo_identity_ok,
                )

    position_order = {"G": 0, "D": 1, "M": 2, "F": 3}
    return sorted(
        squad.values(),
        key=lambda player: (
            position_order.get(player["position"], 9),
            player["number"] is None,
            player["number"] or 999,
            player["name"].casefold(),
        ),
    )


def _match_row(match, team, logos):
    is_home = match.home_team_id == team.pk

    opponent = (
        match.away_team
        if is_home
        else match.home_team
    )

    result = None

    if (
        match.home_score is not None
        and match.away_score is not None
    ):
        team_score = (
            match.home_score
            if is_home
            else match.away_score
        )

        opponent_score = (
            match.away_score
            if is_home
            else match.home_score
        )

        if team_score > opponent_score:
            result = "W"
        elif team_score < opponent_score:
            result = "L"
        else:
            result = "D"

    tournament_name = _tournament_display(
        match.tournament
    )

    fixture_state, status_label = FUTURE_STATUS_PRESENTATION.get(
        (match.status or "").strip().lower(),
        ((match.status or "unknown").strip().lower(), match.status or "Unknown"),
    )

    return {
        "match": match,
        "match_url": reverse(
            "web:match-detail",
            kwargs={
                "match_id": match.pk,
            },
        ),

        # Keep opponent fields for backwards compatibility.
        "opponent": opponent,
        "opponent_url": team_url(opponent),
        "opponent_logo": logos.get(
            opponent.pk
        ),

        # Full fixture representation for Team Center.
        "home_team": match.home_team,
        "away_team": match.away_team,

        "home_logo": logos.get(
            match.home_team_id
        ),
        "away_logo": logos.get(
            match.away_team_id
        ),

        "home_is_current": (
            match.home_team_id == team.pk
        ),
        "away_is_current": (
            match.away_team_id == team.pk
        ),

        "home_score": match.home_score,
        "away_score": match.away_score,

        "tournament_name": tournament_name,
        "venue": "H" if is_home else "A",
        "result": result,
        "fixture_state": fixture_state,
        "status_label": status_label,
        "is_confirmed_schedule": fixture_state == "scheduled",

        "score": (
            f"{match.home_score}:"
            f"{match.away_score}"
            if (
                match.home_score is not None
                and match.away_score is not None
            )
            else None
        ),
    }


def team_future_matches(team, *, now=None):
    """Canonical, uncapped future schedule used by HTML, API and audits."""
    now = now or timezone.now()
    return (
        Match.objects
        .filter(
            Q(home_team=team) | Q(away_team=team),
            start_timestamp__gt=now,
        )
        .select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        )
        .order_by("start_timestamp", "pk")
    )


def _finished_team_form(team, *, now, days=365):
    """Real completed canonical scores by venue/month, never fixture guesses."""
    from collections import defaultdict
    from datetime import timedelta
    results = (
        Match.objects.filter(
            Q(home_team=team) | Q(away_team=team),
            status="finished",
            start_timestamp__gte=now-timedelta(days=days),
            start_timestamp__lt=now,
            home_score__isnull=False,
            away_score__isnull=False,
        ).order_by("-start_timestamp","-pk").values_list(
            "home_team_id","home_score","away_score","start_timestamp"
        )[:600]
    )
    buckets=defaultdict(lambda: {"played":0,"wins":0,"draws":0,
                                 "losses":0,"gf":0,"ga":0})
    for home_id, home_score, away_score, when in results:
        venue="home" if home_id==team.pk else "away"
        gf=home_score if venue=="home" else away_score
        ga=away_score if venue=="home" else home_score
        month=timezone.localtime(when).strftime("%Y-%m")
        for key in ((month,"all"),(month,venue),("season","all"),
                    ("season",venue)):
            b=buckets[key]
            b["played"]+=1
            b["gf"]+=gf
            b["ga"]+=ga
            key_result="wins" if gf>ga else "draws" if gf==ga else "losses"
            b[key_result]+=1
    def wrap(b):
        return dict(b) if b else {"played":0,"wins":0,"draws":0,
                                  "losses":0,"gf":0,"ga":0}
    months=sorted({key[0] for key in buckets if key[0]!="season"},reverse=True)
    return {
        "overall":wrap(buckets.get(("season","all"))),
        "home":wrap(buckets.get(("season","home"))),
        "away":wrap(buckets.get(("season","away"))),
        "months":[{
            "month":month,"all":wrap(buckets.get((month,"all"))),
            "home":wrap(buckets.get((month,"home"))),
            "away":wrap(buckets.get((month,"away"))),
        } for month in months],
        "source":"canonical_finished_scores",
    }


def build_team_center(team):
    now = timezone.now()

    base = (
        Match.objects
        .filter(
            Q(home_team=team)
            | Q(away_team=team)
        )
        .select_related(
            "home_team",
            "away_team",
            "tournament",
            "season",
        )
    )

    recent = list(
        base
        .filter(
            start_timestamp__lte=now,
            home_score__isnull=False,
            away_score__isnull=False,
        )
        .order_by(
            "-start_timestamp"
        )[:15]
    )

    upcoming = list(team_future_matches(team, now=now))

    related_team_ids = {
        team.pk,
    }

    for match in (
        recent
        + upcoming
    ):
        related_team_ids.add(
            match.home_team_id
        )
        related_team_ids.add(
            match.away_team_id
        )

    logos = _logo_map(
        related_team_ids
    )

    reference_match = (
        upcoming[0]
        if upcoming
        else (
            recent[0]
            if recent
            else None
        )
    )

    current_tournament = None

    if reference_match:
        current_tournament = _tournament_display(
            reference_match.tournament
        )

    squad = _build_team_squad(
        team,
        reference_match,
    )

    from web.services.provider_product_enrichment import (
        enrich_official_api_squad, team_stadium,
    )
    # Never cross-match PFL/BSD player IDs with API-Football IDs.
    squad_source = (
        "pfl_official" if _pfl_registered_squad(team) else
        "bsd_football" if _bsd_registered_squad(team) else
        "api_football" if (_official_registered_squad(team) or _delivered_api_registered_squad(team)) else
        "match_history"
    )
    if squad_source == "api_football":
        squad = enrich_official_api_squad(squad)
    if squad_source == "api_football" or any(
        p.get("api_identity_verified") for p in squad
    ):
        from web.services.native_player_sections import (
            player_url, published_player_ids,
        )
        api_native_players = [
            p for p in squad
            if squad_source == "api_football" or p.get("api_identity_verified")
        ]
        verified_profile_ids = published_player_ids(
            [p.get("id") for p in api_native_players]
        )
        for player in api_native_players:
            if str(player.get("id")) in verified_profile_ids:
                player["profile_url"] = player_url(player["id"])
    stadium = team_stadium(team)

    return {
        "team": team,
        "team_logo": logos.get(
            team.pk
        ),
        "team_url": team_url(team),
        "current_tournament": (
            current_tournament
        ),
        "recent_matches": [
            _match_row(
                match,
                team,
                logos,
            )
            for match in recent
        ],
        "upcoming_matches": [
            _match_row(
                match,
                team,
                logos,
            )
            for match in upcoming
        ],
        "squad": squad,
        "squad_available": bool(squad),
        "squad_is_registered": bool(_bsd_registered_squad(team) or _official_registered_squad(team) or _delivered_api_registered_squad(team) or _pfl_registered_squad(team)),
        "squad_source": squad_source,
        "stadium": stadium,
        "team_form": _finished_team_form(team,now=now),
    }
