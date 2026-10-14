"""Official PFL 2026/27 registered squads -> RAW -> verified Team.raw_data.

Public team pages /team/view/<native ID> contain registrations, not starting XIs.
Use only the existing PFL->canonical team mapping corroborated by >=2 exact
canonical fixture links. The PFL provider stays DISABLED for its staging-only
six-feed collector; this opt-in command is independent and fail-closed.
At most 8 requests per cycle, 72-hour retry spacing and 40/day cap; no model writes.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from web.services.media import official_pfl_player_photo_url

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from football.models import Team
from web.services.player_nationality import country_code
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun,
    ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotCapability,
)

PROVIDER = "pfl_official"
MAX_PER_CYCLE = 8
MAX_DAILY_HTTP = 40
MAX_HTML = 1_200_000
RETRY_HOURS = 72
PLAYER_LINK = re.compile(r"(?:^|/)player/view/([1-9][0-9]*)(?:[/?#]|$)")
ROLE_NAMES = ("воротар", "захисник", "півзахисник", "нападник")


class _PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self.images = []  # (position in text token stream, trusted photo)
        self.link = None
        self.ignore = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.ignore += 1
        if tag == "a":
            self.link = dict(attrs).get("href")
        elif tag == "img" and not self.ignore:
            # Keep markup position; never insert image tokens into the legacy
            # roster parser or shift its verified field boundaries.
            raw = dict(attrs).get("src") or ""
            photo = official_pfl_player_photo_url(raw)
            if photo:
                self.images.append((len(self.tokens), photo))

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.ignore = max(0, self.ignore - 1)
        if tag == "a":
            self.link = None

    def handle_data(self, data):
        value = " ".join(data.split())
        if value and not self.ignore:
            self.tokens.append((value, self.link))


def _field(tokens, start, stop, label):
    for i in range(start, stop):
        value = tokens[i][0]
        if label.casefold() in value.casefold():
            tail = value.split(":", 1)[-1].strip()
            if tail and tail.casefold() != label.casefold():
                return tail
            if i + 1 < stop:
                return tokens[i + 1][0]
    return ""


def _gallery_photos(page, head, end, players):
    """Match an official image to an unambiguous name on the SAME team page.

    Gallery cards display portrait + surname + given-name/patronymic; official
    registration rows separately carry the immutable native player ID.
    Use exact normalized FULL name, and only a portrait preceding that text.
    An ambiguous or absent gallery image is intentionally not attached.
    """
    expected = {}
    for player in players:
        name = " ".join(str(player["name"]).casefold().split())
        expected.setdefault(name, []).append(player)
    matched = {}
    images = [(index, src) for index, src in page.images if head < index < end]
    for n, (index, src) in enumerate(images):
        next_image = images[n + 1][0] if n + 1 < len(images) else end
        # Do not search a neighboring card or a later hidden roster table.
        token_window = page.tokens[index:min(next_image, index + 5)]
        pieces = []
        for value, _ in token_window:
            if re.fullmatch(r"\d{2}\.\d{2}\.\d{2,4}", value):
                break
            pieces.append(value)
            candidate = " ".join(" ".join(pieces).casefold().split())
            owners = expected.get(candidate)
            if owners and len(owners) == 1:
                player_id = str(owners[0]["id"])
                matched.setdefault(player_id, set()).add(src)
                break
    # A shared gallery placeholder is not a real per-player portrait.
    single = {pid: next(iter(urls)) for pid, urls in matched.items()
              if len(urls) == 1}
    usage = {}
    for url in single.values():
        usage[url] = usage.get(url, 0) + 1
    return {pid: url for pid, url in single.items() if usage[url] == 1}


def parse_official_roster(html: str) -> list[dict]:
    """Read complete native PFL registration rows, including split link text.

    The real site splits player surname and given name/patronymic into
    separate HTML text nodes, sometimes inside the SAME player anchor.
    Read each 'Футболіст:' field as a whole rather than treating the final
    linked text node as the complete name.
    """
    page = _PageText()
    page.feed(html)
    tokens = page.tokens
    head = next((i for i, (value, _) in enumerate(tokens)
                 if value.casefold() == "склад команди"), -1)
    if head < 0:
        raise ValueError("PFL roster heading missing")
    end = next((i for i in range(head + 1, len(tokens))
                if tokens[i][0].casefold() in (
                    "картки футболіста", "матчі команди",
                )), len(tokens))
    players = []
    seen = set()
    row_labels = [
        i for i in range(head + 1, end)
        if re.match(r"^футболіст\s*:", tokens[i][0], re.IGNORECASE)
    ]
    if not row_labels:
        raise ValueError("PFL player registration fields missing")
    for idx, start in enumerate(row_labels):
        boundary = row_labels[idx + 1] if idx + 1 < len(row_labels) else end
        # Registration attributes before the next player belong to this row.
        before_next = next(
            (j for j in range(start + 1, boundary)
             if re.match(r"^номер\s*:", tokens[j][0], re.IGNORECASE)),
            boundary,
        )
        stop_name = next(
            (j for j in range(start + 1, before_next)
             if re.match(r"^(дата народження|громадянство|амплуа|жовті|червоні)\s*:",
                         tokens[j][0], re.IGNORECASE)),
            before_next,
        )
        label_tail = tokens[start][0].split(":", 1)[-1].strip()
        name_parts = ([label_tail] if label_tail else []) + [
            tokens[j][0] for j in range(start + 1, stop_name)
            if tokens[j][0].strip()
        ]
        full_name = " ".join(" ".join(name_parts).split())
        links = {
            found.group(1)
            for j in range(start, stop_name)
            if (found := PLAYER_LINK.search(tokens[j][1] or ""))
        }
        if len(links) != 1:
            raise ValueError("PFL registration player ID missing or ambiguous")
        native_id = next(iter(links))
        if native_id in seen:
            raise ValueError("Duplicate PFL registration ID")
        seen.add(native_id)
        # Actual PFL profile records generally contain the full Ukrainian
        # surname + name + patronymic. Never accept an isolated two-token
        # first-name/patronymic when the surname has gone missing.
        if (len(full_name.split()) < 2 or len(full_name) > 160
                or not re.search(r"[^\W\d_]", full_name, re.UNICODE)):
            raise ValueError("PFL registration has incomplete name")
        if (len(full_name.split()) == 2 and
                re.search(r"(?:ович|евич|йович|івна|ївна|евна|овна)$",
                          full_name.split()[-1], re.IGNORECASE)):
            raise ValueError("PFL surname missing before patronymic")
        number = None
        for j in range(start - 1, max(head, start - 7), -1):
            if re.match(r"^номер\s*:", tokens[j][0], re.IGNORECASE):
                value = _field(tokens, j, min(start, j + 2), "Номер:")
                if value.isdigit() and 0 <= int(value) <= 99:
                    number = int(value)
                break
        role = _field(tokens, stop_name, before_next, "Амплуа:")
        if role and not any(x in role.casefold() for x in ROLE_NAMES):
            role = ""
        # Only the explicit Громадянство (citizenship) field qualifies.
        # Team nationality or league country is never an acceptable proxy.
        citizen = _field(tokens, start, boundary, "Громадянство:")
        players.append({
            "id": native_id, "name": full_name,
            "number": number, "position": role[:48], "age": None,
            "nationality": country_code(citizen) or "",
        })
    if not 11 <= len(players) <= 100:
        raise ValueError("PFL roster incomplete or HTML layout changed")
    photos = _gallery_photos(page, head, end, players)
    for player in players:
        if str(player["id"]) in photos:
            player["photo"] = photos[str(player["id"])]
    return players

def corroborated_team(provider, row):
    """No fuzzy matching: PFL team ID and at least two consistent fixtures."""
    if (row.decision != "accepted" or row.confidence != 1.0
            or not (row.evidence or {}).get("automated_audit")
            or not row.external_id.isdigit()
            or not row.canonical_object_id):
        return False
    canonical_id = row.canonical_object_id
    valid = set()
    links = ProviderMatchLink.objects.filter(
        provider=provider, is_safe=True,
    ).filter(
        Q(external_home_team_id=row.external_id)
        | Q(external_away_team_id=row.external_id)
    ).select_related("match").order_by("-pk")[:50]
    for link in links:
        match = link.match
        exact_side = (
            link.external_home_team_id == row.external_id
            and match.home_team_id == canonical_id
        ) or (
            link.external_away_team_id == row.external_id
            and match.away_team_id == canonical_id
        )
        if (exact_side and link.source_kickoff and match.start_timestamp
                and abs((link.source_kickoff - match.start_timestamp).total_seconds()) <= 300
                and (link.evidence or {}).get("automated_checks_passed") is True):
            valid.add(match.pk)
        if len(valid) >= 2:
            return True
    return False


def _repair_from_saved_raw(provider, mapping):
    """Recover complete official PFL names or previously rejected pages, HTTP=0.

    Reparse immutable official HTML, preserve old capture times, and use
    native team identities corroborated by two independent fixture links.
    """
    repaired = 0
    snapshots = ProviderRawSnapshot.objects.filter(
        provider=provider,
        collector_version__startswith="pfl_registered_roster_",
        semantic_status__in=("success", "error"),
        fetched_at__gte=timezone.now() - timedelta(days=14),
    ).order_by("-fetched_at", "-pk")
    seen = set()
    for snap in snapshots.iterator(chunk_size=40):
        native = snap.external_team_id
        row = mapping.get(native)
        if row is None or native in seen:
            continue
        source = snap.payload if isinstance(snap.payload, dict) else {}
        html = source.get("html")
        if not isinstance(html, str) or not html:
            continue
        try:
            players = parse_official_roster(html)
        except ValueError:
            continue
        seen.add(native)
        with transaction.atomic():
            team = Team.objects.select_for_update().filter(
                pk=row.canonical_object_id
            ).first()
            if team is None:
                continue
            data = dict(team.raw_data or {})
            old = data.get("pfl_official_current_squad") or {}
            if not isinstance(old, dict):
                old = {}
            if old:
                if str(old.get("team_external_id") or "") != native:
                    continue
                try:
                    from datetime import datetime
                    stamp = datetime.fromisoformat(str(old["captured_at"]))
                    if (stamp.tzinfo is None
                            or stamp > snap.fetched_at + timedelta(minutes=10)):
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
                captured = old["captured_at"]
                if old.get("players") == players:
                    continue
            else:
                # Reprocessing a failed parse is not a fresh observation.
                captured = snap.fetched_at.isoformat()
            data["pfl_official_current_squad"] = {
                "provider": PROVIDER, "team_external_id": native,
                "captured_at": captured, "identity_verified": True,
                "source": "pfl.ua/team/view", "count": len(players),
                "players": players,
            }
            team.raw_data = data
            team.save(update_fields=["raw_data"])
            repaired += 1
    return repaired


def collect(apply=False, *, repair_only=False):
    provider = Provider.objects.filter(slug=PROVIDER).first()
    if provider is None or provider.is_enabled:
        return {"status": "PFL_STAGING_GATE", "http": 0}
    content_type = ContentType.objects.get_for_model(Team)
    rows = ProviderEntityLink.objects.filter(
        provider=provider, entity_type="team",
        canonical_content_type=content_type,
        decision="accepted",
    ).order_by("external_id")
    now = timezone.now()
    # Only strict exact-identity matches can be collected or repaired.
    mapped = {row.external_id: row for row in rows
              if corroborated_team(provider, row)}
    used_today = ProviderFetchRun.objects.filter(
        provider=provider, scope_key__startswith="pfl:roster:",
        started_at__gte=now - timedelta(hours=24),
    ).count()
    remaining = max(0, MAX_DAILY_HTTP - used_today)
    limit = min(MAX_PER_CYCLE, remaining)
    due = []
    for native, row in mapped.items():
        if ProviderFetchRun.objects.filter(
            provider=provider, scope_key="pfl:roster:" + native,
            started_at__gte=now - timedelta(hours=RETRY_HOURS),
        ).exists():
            continue
        if len(due) < limit:
            due.append(row)
    if not apply:
        return {"status": "DUE" if due else "COOLDOWN_OR_UNVERIFIED",
                "mapped": len(mapped), "due_now": len(due),
                "daily_remaining": remaining, "http": 0}
    outcome = {"http": 0, "saved": 0, "failed": 0, "players": 0,
               "mapped": len(mapped), "daily_remaining": remaining,
               "repaired_offline": _repair_from_saved_raw(provider, mapped)}
    if repair_only:
        return outcome
    # One absent PFL team page must not prevent collecting either Second
    # League group. Stop immediately for provider bans/network trouble, and
    # after two incompatible HTML pages in one cycle.
    parse_failures = 0
    for index, row in enumerate(due):
        if index:
            time.sleep(0.75)  # Respect the official site's public endpoint.
        native = row.external_id
        path = "/team/view/" + native
        with transaction.atomic():
            locked = Provider.objects.select_for_update().get(pk=provider.pk)
            current = timezone.now()
            if (ProviderFetchRun.objects.filter(
                provider=locked, scope_key="pfl:roster:" + native,
                started_at__gte=current - timedelta(hours=RETRY_HOURS),
            ).exists()
                or ProviderFetchRun.objects.filter(
                    provider=locked, scope_key__startswith="pfl:roster:",
                    started_at__gte=current - timedelta(hours=24),
                ).count() >= MAX_DAILY_HTTP):
                continue
            run = ProviderFetchRun.objects.create(
                provider=locked, capability="player_identity",
                scope_key="pfl:roster:" + native,
                scope={"team_id": row.canonical_object_id, "pfl_team_id": native},
                status="running", request_count=1,
            )
        outcome["http"] += 1
        html = None
        error = ""
        try:
            request = Request(
                "https://pfl.ua" + path,
                headers={"User-Agent": "Magicscore/1.0", "Accept": "text/html"},
            )
            with urlopen(request, timeout=15) as response:
                if response.status != 200:
                    raise ValueError("PFL HTTP status not 200")
                body = response.read(MAX_HTML + 1)
                if len(body) > MAX_HTML:
                    raise ValueError("PFL response exceeds safety limit")
                html = body.decode("utf-8")
            players = parse_official_roster(html)
        except (HTTPError, URLError, OSError, ValueError, UnicodeError) as exc:
            error = (
                f"HTTP_{exc.code}" if isinstance(exc, HTTPError)
                else type(exc).__name__
            )
            players = []
            outcome.setdefault("failure_types", {}).setdefault(error, 0)
            outcome["failure_types"][error] += 1
        stamp = timezone.now()
        with transaction.atomic():
            run.status = "success" if players else "failed"
            run.finished_at = stamp
            run.success_count = int(bool(players))
            run.error_count = int(not players)
            run.error = error
            run.save(update_fields=[
                "status", "finished_at", "success_count", "error_count", "error",
            ])
            if players and html is not None:
                raw = html.encode("utf-8")
                snapshot = ProviderRawSnapshot.objects.create(
                    provider=provider, fetch_run=run,
                    capability="player_identity", phase="prematch",
                    endpoint=path, request_key="pfl:roster:" + native,
                    external_team_id=native, fetched_at=stamp,
                    http_status=200, semantic_status="success",
                    payload={"html": html}, payload_size_bytes=len(raw),
                    content_sha256=hashlib.sha256(raw).hexdigest(),
                    collector_version="pfl_registered_roster_v1",
                    schema_version="public_html_v1",
                    metadata={"model_eligible": False, "current_club_roster": True,
                              "identity_evidence": "accepted_id_plus_two_fixture_links"},
                )
                ProviderSnapshotCapability.objects.create(
                    snapshot=snapshot, capability="player_identity",
                    semantic_status="success", item_count=len(players),
                )
                team = Team.objects.select_for_update().get(pk=row.canonical_object_id)
                data = dict(team.raw_data or {})
                data["pfl_official_current_squad"] = {
                    "provider": PROVIDER,
                    "team_external_id": native,
                    "captured_at": stamp.isoformat(),
                    "identity_verified": True,
                    "source": "pfl.ua/team/view",
                    "count": len(players),
                    "players": players,
                }
                team.raw_data = data
                team.save(update_fields=["raw_data"])
                outcome["saved"] += 1
                outcome["players"] += len(players)
            else:
                outcome["failed"] += 1
                # Keep a successful HTTP response even when its layout cannot
                # be parsed: an immutable RAW receipt permits offline repair.
                if html is not None:
                    raw = html.encode("utf-8")
                    ProviderRawSnapshot.objects.create(
                        provider=provider, fetch_run=run,
                        capability="player_identity", phase="unknown",
                        endpoint=path, request_key="pfl:roster:" + native,
                        external_team_id=native, fetched_at=stamp,
                        http_status=200, semantic_status="error",
                        payload={"html": html}, payload_size_bytes=len(raw),
                        content_sha256=hashlib.sha256(raw).hexdigest(),
                        collector_version="pfl_registered_roster_v2",
                        schema_version="public_html_v1",
                        metadata={"model_eligible": False,
                                  "parse_rejected": True,
                                  "error_type": error},
                    )
        if not players:
            if error == "ValueError":
                parse_failures += 1
                if parse_failures >= 2:
                    break
                continue
            if error == "HTTP_404":
                continue
            # 401 / 403 / 429, server errors, timeouts, unexpected
            # network faults -> stop immediately to protect the source.
            break
    return outcome


class Command(BaseCommand):
    help = "Collect registered PFL First/Second League team rosters, safely."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--repair-only", action="store_true",
                            help="Reparse saved RAW; absolutely no provider HTTP")

    def handle(self, *args, **options):
        self.stdout.write(
            "PFL CLUB ROSTERS: " + repr(collect(
                apply=options["apply"], repair_only=options["repair_only"]
            ))
        )
