"""Recover already downloaded career facts for today's source-proven active players.

No provider HTTP, no queue creation, no quota changes, no Product Sync cursor
advance. An independent descending checkpoint prevents empty RAW from starving
older useful receipts. All immutable RAW stays untouched.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Count, Exists, Max, OuterRef
from django.utils import timezone

from provider_data.archive_models import (
    ProviderArchiveEntityObservation as Observation,
    ProviderArchiveReceipt as Receipt,
    ProviderArchiveTask as Task,
)
from provider_data.archive_projection import project_archive_entities
from provider_data.management.commands.prioritize_active_player_careers import (
    _id, find_active_players,
)
from provider_data.models import Provider

ENDPOINTS = (
    "/players", "/players/profiles", "/players/teams",
    "/transfers", "/injuries", "/sidelined", "/trophies",
)
TYPED_KINDS = (
    "player", "player_team_history", "transfer_history",
    "injury", "sidelined", "player_trophies",
)


def source_player_id(receipt):
    """Use the exact recorded request AND queue owner, not response-name joins."""
    task = receipt.task
    if receipt.endpoint not in ENDPOINTS or task.endpoint != receipt.endpoint:
        return None
    key = "id" if receipt.endpoint == "/players" else "player"
    own = _id(task.resource_id)
    if (not own or task.resource_kind not in ("player", "player_season")
            or (receipt.endpoint == "/players") !=
               (task.resource_kind == "player_season")):
        return None
    if (not isinstance(task.params, dict)
            or not isinstance(receipt.params, dict)
            or _id(task.params.get(key)) != own
            or _id(receipt.params.get(key)) != own):
        return None
    if receipt.endpoint == "/players":
        year = receipt.params.get("season")
        if type(year) is not int or not 1900 <= year <= timezone.now().year + 1:
            return None
        if task.params.get("season") != year:
            return None
    return own


def valid_native_response(receipt, payload, player_id):
    """Never project foreign player cards from a mismatched saved receipt."""
    if not isinstance(payload, dict) or payload.get("errors"):
        return False
    response = payload.get("response")
    if not isinstance(response, list) or len(response) > 3000:
        return False
    echo = payload.get("parameters")
    key = "id" if receipt.endpoint == "/players" else "player"
    if isinstance(echo, dict) and echo.get(key) is not None:
        if _id(echo[key]) != player_id:
            return False
    if receipt.endpoint in ("/players/teams", "/trophies"):
        return all(isinstance(row, dict) for row in response)
    for row in response:
        if not isinstance(row, dict):
            return False
        person = row.get("player")
        if not isinstance(person, dict) or _id(person.get("id")) != player_id:
            return False
        if receipt.endpoint == "/players":
            for stats in row.get("statistics") or ():
                if not isinstance(stats, dict):
                    return False
                league = stats.get("league")
                if not isinstance(league, dict):
                    continue
                year = league.get("season")
                if type(year) is int and year != receipt.params["season"]:
                    return False
    return True


def _cursor_read(path, high):
    if path.is_symlink():
        raise CommandError("Unsafe symlink cursor")
    if not path.exists():
        return high + 1
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CommandError("Unreadable cursor") from exc
    if (not isinstance(value, dict) or value.get("version") != 1
            or type(value.get("before_id")) is not int
            or not 0 <= value["before_id"] <= high + 1):
        raise CommandError("Invalid active-player cursor")
    return value["before_id"] or high + 1


def _cursor_write(path, before_id):
    if path.is_symlink():
        raise CommandError("Unsafe symlink cursor")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "before_id": before_id}, f)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _new_seasons(rows, owner):
    seasons = set()
    for obs in rows:
        if (obs.entity_type != "player" or obs.external_id != owner
                or obs.receipt.endpoint != "/players"
                or not isinstance(obs.data, dict)):
            continue
        for item in obs.data.get("statistics") or ():
            if not isinstance(item, dict):
                continue
            team, league = item.get("team"), item.get("league")
            if not isinstance(team, dict) or not isinstance(league, dict):
                continue
            year, team_id, league_id = league.get("season"), _id(team.get("id")), _id(league.get("id"))
            if type(year) is int and 1900 <= year <= 2100 and team_id and league_id:
                seasons.add((owner, year, team_id, league_id))
    return seasons


class Command(BaseCommand):
    help = "Index saved RAW for current verified active player IDs; HTTP=0."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--max-players", type=int, default=2000)
        parser.add_argument("--max-receipts", type=int, default=500)
        parser.add_argument("--checkpoint-file", required=True)

    def handle(self, *args, **options):
        max_players = options["max_players"]
        maximum = options["max_receipts"]
        if not 1 <= max_players <= 2500 or not 1 <= maximum <= 2000:
            raise CommandError("Unsafe player/receipt limit")
        cursor_path = Path(options["checkpoint_file"])
        if not cursor_path.is_absolute():
            raise CommandError("Checkpoint must be absolute")
        provider = Provider.objects.filter(slug="api_football").first()
        if not provider:
            raise CommandError("API-Football provider missing")

        _, _, _, active = find_active_players(
            provider, now=timezone.now(), max_players=max_players,
        )
        if not active:
            self.stdout.write("ACTIVE RAW RECOVERY: active=0 processed=0 typed_new=0 HTTP=0")
            return

        base = Receipt.objects.filter(
            provider=provider, endpoint__in=ENDPOINTS,
            http_status=200, payload_json_valid=True,
            task__resource_kind__in=("player", "player_season"),
            task__resource_id__in=active,
        )
        high = base.aggregate(high=Max("pk"))["high"] or 0
        before = _cursor_read(cursor_path, high)
        prior = Observation.objects.filter(
            receipt_id=OuterRef("pk"), entity_type__in=TYPED_KINDS,
        )
        # Read only receipts lacking typed player projections. A descending
        # checkpoint means empty/error-shaped RAW cannot starve earlier facts.
        window = (
            base.filter(pk__lt=before, pk__lte=high)
            .annotate(already=Exists(prior))
            .filter(already=False)
            .select_related("provider", "task")
            .order_by("-pk")
        )
        batch = list(window[:maximum])
        states = {
            r["status"]: r["n"] for r in
            Task.objects.filter(
                provider=provider, resource_id__in=active,
                resource_kind__in=("player", "player_season"),
                endpoint__in=ENDPOINTS,
            ).values("status").annotate(n=Count("id"))
        }
        if not options["apply"]:
            self.stdout.write(
                "ACTIVE RAW RECOVERY DRY RUN: "
                f"active={len(active)} candidates={len(batch)} "
                f"before={before} high={high} task_status={states} "
                "HTTP=0 DB_WRITES=0"
            )
            return

        processed = accepted = rejected = empty = typed_new = 0
        recovered = set()
        recovered_seasons = set()
        cursor = before
        for receipt in batch:
            pid = source_player_id(receipt)
            if pid not in active:
                rejected += 1
                cursor = receipt.pk
                processed += 1
                continue
            try:
                payload = receipt.json()
            except (OSError, ValueError, EOFError, UnicodeError) as exc:
                raise CommandError(
                    f"Unreadable immutable receipt {receipt.pk}: {type(exc).__name__}; "
                    "checkpoint unchanged, safe to retry"
                ) from exc
            if not valid_native_response(receipt, payload, pid):
                rejected += 1
            elif not payload["response"]:
                empty += 1
            else:
                with transaction.atomic():
                    previous = set(Observation.objects.filter(
                        receipt=receipt, entity_type__in=TYPED_KINDS,
                    ).values_list("pk", flat=True))
                    project_archive_entities(receipt, payload)
                    rows = list(Observation.objects.filter(
                        receipt=receipt, entity_type__in=TYPED_KINDS,
                    ).exclude(pk__in=previous).select_related("receipt"))
                    valid_rows = [r for r in rows if r.external_id == pid]
                    if len(valid_rows) != len(rows):
                        # The transaction must roll back all new rows if a
                        # projector ever emits an unexpected native identity.
                        raise CommandError(
                            f"Foreign projection in receipt {receipt.pk}; "
                            "manual integrity review required"
                        )
                if valid_rows:
                    accepted += 1
                    typed_new += len(valid_rows)
                    recovered.add(pid)
                    recovered_seasons.update(_new_seasons(valid_rows, pid))
                else:
                    empty += 1
            cursor = receipt.pk
            processed += 1
        # File is independent from Product Sync ACK cursors, which are
        # advanced only by a confirmed remote import.
        _cursor_write(cursor_path, cursor if processed else 0)
        self.stdout.write(self.style.SUCCESS(
            "ACTIVE RAW RECOVERY: "
            f"active={len(active)} processed={processed} accepted={accepted} "
            f"rejected={rejected} empty={empty} typed_new={typed_new} "
            f"players_new_typed={len(recovered)} "
            f"season_league_club_keys_in_new_rows={len(recovered_seasons)} "
            f"cursor={cursor if processed else 0} "
            f"task_status={states} HTTP=0 NEW_TASKS=0 "
            "PRODUCT_SYNC_ACK=NOT_CLAIMED"
        ))
