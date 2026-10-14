"""Official PFL 2026/27 registered squads -> RAW -> verified Team.raw_data.

Public team pages /team/view/<native ID> contain registrations, not starting XIs.
Use only the existing PFL->canonical team mapping corroborated by >=2 exact
canonical fixture links. The PFL provider stays DISABLED for its staging-only
six-feed collector; this opt-in command is independent and fail-closed.
At most 3 requests per cycle, 23-hour retry spacing per club, no model writes.
"""
from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from football.models import Team
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderFetchRun,
    ProviderMatchLink, ProviderRawSnapshot, ProviderSnapshotCapability,
)

PROVIDER = "pfl_official"
MAX_PER_CYCLE = 3
MAX_HTML = 1_200_000
RETRY_HOURS = 23
PLAYER_LINK = re.compile(r"(?:^|/)player/view/([1-9][0-9]*)(?:[/?#]|$)")
ROLE_NAMES = ("воротар", "захисник", "півзахисник", "нападник")


class _PageText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tokens = []
        self.link = None
        self.ignore = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.ignore += 1
        if tag == "a":
            self.link = dict(attrs).get("href")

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


def parse_official_roster(html: str) -> list[dict]:
    """Extract PFL-linked native player IDs, never infer IDs from names."""
    page = _PageText()
    page.feed(html)
    tokens = page.tokens
    head = next((i for i, (value, _) in enumerate(tokens)
                 if value.casefold() == "склад команди"), -1)
    if head < 0:
        raise ValueError("PFL team page has no registered-squad heading")
    end = next((i for i in range(head + 1, len(tokens))
                if tokens[i][0].casefold() in (
                    "картки футболіста", "матчі команди",
                )), len(tokens))
    players = []
    seen = set()
    for i in range(head + 1, end):
        name, href = tokens[i]
        match = PLAYER_LINK.search(href or "")
        if not match or not re.search(r"\S+\s+\S+", name):
            continue
        previous = " ".join(tokens[j][0] for j in range(max(head, i - 5), i))
        if "футболіст:" not in previous.casefold():
            continue
        native_id = match.group(1)
        if native_id in seen:
            raise ValueError("Duplicate PFL player ID on current roster")
        seen.add(native_id)
        # Detail list: Номер / Футболіст / Дата народження / Амплуа.
        previous_start = max(head, i - 14)
        preceding_number = ""
        for j in range(i - 1, previous_start - 1, -1):
            if "номер:" in tokens[j][0].casefold():
                preceding_number = _field(tokens, j, min(i, j + 2), "Номер:")
                break
        stop = min(end, i + 16)
        for j in range(i + 1, stop):
            if "номер:" in tokens[j][0].casefold():
                stop = j
                break
        role = _field(tokens, i + 1, stop, "Амплуа:")
        if role and not any(x in role.casefold() for x in ROLE_NAMES):
            role = ""
        number = (int(preceding_number) if preceding_number.isdigit()
                  and 0 <= int(preceding_number) <= 99 else None)
        players.append({
            "id": native_id, "name": name.strip()[:160],
            "number": number, "position": role[:48],
            "age": None,
        })
    if not 11 <= len(players) <= 100:
        raise ValueError("PFL roster incomplete or HTML layout changed")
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


def collect(apply=False):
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
    due = []
    for row in rows:
        if not corroborated_team(provider, row):
            continue
        if ProviderFetchRun.objects.filter(
            provider=provider, scope_key="pfl:roster:" + row.external_id,
            started_at__gte=now - timedelta(hours=RETRY_HOURS),
        ).exists():
            continue
        due.append(row)
        if len(due) >= MAX_PER_CYCLE:
            break
    if not apply:
        return {"status": "DUE" if due else "COOLDOWN_OR_UNVERIFIED",
                "due_now": len(due), "http": 0}
    outcome = {"http": 0, "saved": 0, "failed": 0, "players": 0}
    for row in due:
        native = row.external_id
        path = "/team/view/" + native
        with transaction.atomic():
            locked = Provider.objects.select_for_update().get(pk=provider.pk)
            if ProviderFetchRun.objects.filter(
                provider=locked, scope_key="pfl:roster:" + native,
                started_at__gte=timezone.now() - timedelta(hours=RETRY_HOURS),
            ).exists():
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
            error = type(exc).__name__
            players = []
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
        # A blocked or malformed upstream page must not trigger further
        # immediate requests to the same official host in this cycle.
        if not players:
            break
    return outcome


class Command(BaseCommand):
    help = "Collect registered PFL First/Second League team rosters, safely."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        self.stdout.write(
            "PFL CLUB ROSTERS: " + repr(collect(apply=options["apply"]))
        )
