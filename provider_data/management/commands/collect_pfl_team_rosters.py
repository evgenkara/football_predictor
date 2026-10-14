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
        anchor_name, href = tokens[i]
        match = PLAYER_LINK.search(href or "")
        if not match:
            continue
        # Real PFL HTML splits a name: "Футболіст: <SURNAME>" is a
        # text node immediately before <a>NAME PATRONYMIC</a>.
        # The old parser took only anchor_name and lost every surname.
        prefix = None
        for j in range(i - 1, max(head, i - 7) - 1, -1):
            token = tokens[j][0]
            found = re.search(r"футболіст\s*:\s*(.*)", token, re.IGNORECASE)
            if found:
                leading = found.group(1).strip()
                # PFL can split the surname into an additional text node.
                between = [tokens[k][0] for k in range(j + 1, i)
                           if not tokens[k][1]]
                prefix = " ".join([leading, *between]).strip()
                break
            if token.casefold().startswith(("номер:", "дата народження:")):
                break
        if prefix is None:
            continue
        # Two tokens inside the PFL link may be just given name/patronymic.
        # Never silently publish them as a complete club registration name.
        if not prefix and len(anchor_name.split()) < 3:
            raise ValueError("PFL surname unavailable for linked player")
        full_name = " ".join((prefix, anchor_name)).strip()
        # Sometimes the source puts the whole name inside the link;
        # do not duplicate a surname in that alternative structure.
        if prefix and anchor_name.casefold().startswith(prefix.casefold() + " "):
            full_name = anchor_name.strip()
        if (len(full_name.split()) < 2 or len(full_name) > 160
                or not re.search(r"[^\W\d_]", full_name, flags=re.UNICODE)):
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
            "id": native_id, "name": full_name,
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


def _repair_from_saved_raw(provider, mapping):
    """Reparse old official PFL HTML with full surnames, without HTTP.

    Preserve original capture time and only replace records when newer RAW
    is not superseded by a more recent official capture.
    """
    repaired = 0
    snapshots = ProviderRawSnapshot.objects.filter(
        provider=provider,
        collector_version__startswith="pfl_registered_roster_",
        semantic_status="success",
    ).order_by("-fetched_at", "-pk")
    seen = set()
    for snap in snapshots.iterator(chunk_size=40):
        native = snap.external_team_id
        row = mapping.get(native)
        if row is None or native in seen:
            continue
        seen.add(native)
        source = snap.payload if isinstance(snap.payload, dict) else {}
        html = source.get("html")
        if not isinstance(html, str) or not html:
            continue
        try:
            players = parse_official_roster(html)
        except ValueError:
            continue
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
            if str(old.get("team_external_id") or "") != native:
                continue
            captured_at = old.get("captured_at") or ""
            try:
                from datetime import datetime
                old_at = datetime.fromisoformat(captured_at)
                if (old_at.tzinfo is None
                        or old_at > snap.fetched_at + timedelta(minutes=10)):
                    continue
            except (TypeError, ValueError):
                continue
            if old.get("players") == players:
                continue
            updated = dict(old)
            updated["players"] = players
            updated["count"] = len(players)
            # Original capture time stays unchanged: this is parsing repair.
            data["pfl_official_current_squad"] = updated
            team.raw_data = data
            team.save(update_fields=["raw_data"])
            repaired += 1
    return repaired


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
