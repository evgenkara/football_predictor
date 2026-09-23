from __future__ import annotations

import gzip
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.utils import timezone

from football.models import (
    ExternalTeamId,
    ExternalTournamentId,
    Match,
    RawMatchData,
    Season,
    Team,
    Tournament,
    TournamentStandings,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)


SCHEMA_VERSION = 5
MODEL_VERSION = "magicscore_1x2_v0.9.1"
SNAPSHOT_LABEL = "PROSPECTIVE"


class ProductSyncJSONEncoder(DjangoJSONEncoder):
    """Django JSON encoder preserving full datetime precision."""

    def default(self, obj):
        if isinstance(obj, datetime):
            return obj.isoformat(timespec="microseconds")

        return super().default(obj)

MODEL_ORDER = (
    ("football.Tournament", Tournament),
    ("football.Team", Team),
    (
        "football.ExternalTournamentId",
        ExternalTournamentId,
    ),
    (
        "football.ExternalTeamId",
        ExternalTeamId,
    ),
    ("football.Season", Season),
    ("football.Match", Match),
    (
        "football.RawMatchData",
        RawMatchData,
    ),
    (
        "football.TournamentStandings",
        TournamentStandings,
    ),
    (
        "predictions.ApiFootballOddsSnapshot",
        ApiFootballOddsSnapshot,
    ),
    (
        "predictions.MagicscorePredictionSnapshot",
        MagicscorePredictionSnapshot,
    ),
    (
        "predictions.OfficialPick",
        OfficialPick,
    ),
)

EXCLUDED_FIELDS = {
    "football.Tournament": set(),
    "football.Team": {"raw_data"},
    "football.ExternalTournamentId": set(),
    "football.ExternalTeamId": set(),
    "football.Season": {"raw_data"},
    "football.Match": {"raw_data"},
    "football.RawMatchData": set(),
    "football.TournamentStandings": set(),
    # Official Pick freezes all publication-relevant odds values.
    # The raw bookmaker envelope is not required on the product VPS.
    "predictions.ApiFootballOddsSnapshot": {"raw_data"},
    "predictions.MagicscorePredictionSnapshot": set(),
    "predictions.OfficialPick": set(),
}


def _field_names(label, model):
    excluded = EXCLUDED_FIELDS[label]

    return [
        field.attname
        for field in model._meta.concrete_fields
        if field.name not in excluded
    ]


def _records(label, model, queryset):
    fields = _field_names(label, model)

    return {
        "fields": fields,
        "rows": list(
            queryset
            .order_by("pk")
            .values(*fields)
        ),
    }


def build_product_payload(
    *,
    past_days=3,
    future_days=14,
    history_days=365,
    now=None,
):
    now = now or timezone.now()

    window_start = now - timedelta(days=past_days)
    window_end = now + timedelta(days=future_days)

    product_matches = Match.objects.filter(
        start_timestamp__gte=window_start,
        start_timestamp__lt=window_end,
    )

    # Keep this ID set scoped to the public product window.
    #
    # Predictions, Official Picks and their odds must NOT expand
    # into historical context.
    match_ids = list(
        product_matches.values_list(
            "pk",
            flat=True,
        )
    )

    product_team_ids = set(
        product_matches.values_list(
            "home_team_id",
            flat=True,
        )
    )
    product_team_ids.update(
        product_matches.values_list(
            "away_team_id",
            flat=True,
        )
    )
    product_team_ids.discard(None)

    # Match-analysis context.
    #
    # The production VPS needs enough canonical finished-match
    # history to build form and H2H for teams that currently have
    # matches in the product window.
    #
    # Raw provider archives, historical predictions, picks and odds
    # are intentionally NOT included here.
    history_start = (
        now - timedelta(days=history_days)
    )

    history_home_matches = Match.objects.filter(
        start_timestamp__gte=history_start,
        start_timestamp__lt=now,
        status="finished",
        home_team_id__in=product_team_ids,
    )

    history_away_matches = Match.objects.filter(
        start_timestamp__gte=history_start,
        start_timestamp__lt=now,
        status="finished",
        away_team_id__in=product_team_ids,
    )

    history_match_ids = list(
        (
            history_home_matches
            | history_away_matches
        )
        .values_list(
            "pk",
            flat=True,
        )
    )

    context_match_ids = set(match_ids)
    context_match_ids.update(
        history_match_ids
    )

    matches = Match.objects.filter(
        pk__in=context_match_ids
    )

    # Product Match Center data is intentionally bounded.
    #
    # We do NOT copy the historical RawMatchData archive
    # to the public VPS.
    match_center_start = (
        now - timedelta(hours=30)
    )

    match_center_end = (
        now + timedelta(hours=6)
    )

    match_center_match_ids = list(
        product_matches
        .filter(
            start_timestamp__gte=match_center_start,
            start_timestamp__lt=match_center_end,
        )
        .values_list(
            "pk",
            flat=True,
        )
    )

    team_ids = set(
        matches.values_list("home_team_id", flat=True)
    )
    team_ids.update(
        matches.values_list("away_team_id", flat=True)
    )

    season_ids = set(
        matches.values_list("season_id", flat=True)
    )
    season_ids.discard(None)

    seasons = Season.objects.filter(
        pk__in=season_ids
    )

    tournament_ids = set(
        matches.values_list(
            "tournament_id",
            flat=True,
        )
    )
    tournament_ids.update(
        seasons.values_list(
            "tournament_id",
            flat=True,
        )
    )
    tournament_ids.discard(None)

    standings_season_ids = set(
        product_matches.values_list(
            "season_id",
            flat=True,
        )
    )
    standings_season_ids.discard(None)

    standings_seasons = Season.objects.filter(
        pk__in=standings_season_ids
    )

    standings_tournament_ids = set(
        product_matches.values_list(
            "tournament_id",
            flat=True,
        )
    )
    standings_tournament_ids.update(
        standings_seasons.values_list(
            "tournament_id",
            flat=True,
        )
    )
    standings_tournament_ids.discard(None)

    teams = Team.objects.filter(
        pk__in=team_ids
    )

    tournaments = Tournament.objects.filter(
        pk__in=tournament_ids
    )

    external_team_ids = (
        ExternalTeamId.objects
        .filter(
            team_id__in=team_ids,
            provider="api_football",
        )
    )

    external_tournament_ids = (
        ExternalTournamentId.objects
        .filter(
            tournament_id__in=tournament_ids,
            provider="api_football",
        )
    )

    match_center_raw = (
        RawMatchData.objects
        .filter(
            match_id__in=match_center_match_ids,
            provider="api_football",
            data_type__in=(
                RawMatchData.DataType.FIXTURE,
                RawMatchData.DataType.EVENT,
                RawMatchData.DataType.STATISTICS,
                RawMatchData.DataType.LINEUPS,
            ),
        )
    )

    standings = (
        TournamentStandings.objects
        .filter(
            tournament_id__in=standings_tournament_ids,
            season_id__in=standings_season_ids,
            provider="api_football",
        )
    )

    snapshots = (
        MagicscorePredictionSnapshot.objects
        .filter(
            match_id__in=match_ids,
            model_version=MODEL_VERSION,
            snapshot_label__iexact=SNAPSHOT_LABEL,
        )
    )

    official_picks = (
        OfficialPick.objects
        .filter(
            match_id__in=match_ids,
            selection_version=OfficialPick.SELECTION_VERSION_V1,
        )
    )

    official_odds_snapshot_ids = list(
        official_picks.values_list(
            "odds_snapshot_id",
            flat=True,
        )
    )

    official_odds_snapshots = (
        ApiFootballOddsSnapshot.objects
        .filter(
            pk__in=official_odds_snapshot_ids,
        )
    )

    sections = {
        "football.Tournament": _records(
            "football.Tournament",
            Tournament,
            tournaments,
        ),
        "football.Team": _records(
            "football.Team",
            Team,
            teams,
        ),
        "football.ExternalTournamentId": _records(
            "football.ExternalTournamentId",
            ExternalTournamentId,
            external_tournament_ids,
        ),
        "football.ExternalTeamId": _records(
            "football.ExternalTeamId",
            ExternalTeamId,
            external_team_ids,
        ),
        "football.Season": _records(
            "football.Season",
            Season,
            seasons,
        ),
        "football.Match": _records(
            "football.Match",
            Match,
            matches,
        ),
        "football.RawMatchData": _records(
            "football.RawMatchData",
            RawMatchData,
            match_center_raw,
        ),
        "football.TournamentStandings": _records(
            "football.TournamentStandings",
            TournamentStandings,
            standings,
        ),
        "predictions.ApiFootballOddsSnapshot": _records(
            "predictions.ApiFootballOddsSnapshot",
            ApiFootballOddsSnapshot,
            official_odds_snapshots,
        ),
        "predictions.MagicscorePredictionSnapshot": _records(
            "predictions.MagicscorePredictionSnapshot",
            MagicscorePredictionSnapshot,
            snapshots,
        ),
        "predictions.OfficialPick": _records(
            "predictions.OfficialPick",
            OfficialPick,
            official_picks,
        ),
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "generated_at": now,
        "window": {
            "start": window_start,
            "end": window_end,
        },
        "sections": sections,
    }


def write_product_payload(payload, output_path):
    output = Path(output_path)
    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    temporary = output.with_name(
        output.name + ".tmp"
    )

    with gzip.open(
        temporary,
        "wt",
        encoding="utf-8",
    ) as handle:
        json.dump(
            payload,
            handle,
            cls=ProductSyncJSONEncoder,
            ensure_ascii=False,
            separators=(",", ":"),
        )

    os.replace(temporary, output)


def read_product_payload(input_path):
    with gzip.open(
        input_path,
        "rt",
        encoding="utf-8",
    ) as handle:
        payload = json.load(handle)

    if payload.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeError(
            "Unsupported product sync schema version"
        )

    if payload.get("model_version") != MODEL_VERSION:
        raise RuntimeError(
            "Unexpected Magicscore model version"
        )

    return payload


def _coerce_row(model, row):
    field_map = {
        field.attname: field
        for field in model._meta.concrete_fields
    }

    result = {}

    for key, value in row.items():
        field = field_map[key]

        if value is None:
            result[key] = None
        else:
            result[key] = field.to_python(value)

    return result


def _sync_section(
    *,
    label,
    model,
    section,
):
    expected_fields = _field_names(
        label,
        model,
    )

    if section.get("fields") != expected_fields:
        raise RuntimeError(
            f"Schema mismatch for {label}"
        )

    rows = section.get("rows", [])

    pk_attname = model._meta.pk.attname

    ids = [
        row[pk_attname]
        for row in rows
    ]

    if len(ids) != len(set(ids)):
        raise RuntimeError(
            f"Duplicate primary keys in {label}"
        )

    existing = model.objects.in_bulk(ids)

    field_map = {
        field.attname: field
        for field in model._meta.concrete_fields
    }

    creates = []
    updates = []
    update_field_names = set()

    immutable = set()

    if model is MagicscorePredictionSnapshot:
        immutable = set(
            MagicscorePredictionSnapshot.PREDICTION_FIELDS
        )

    for raw_row in rows:
        row = _coerce_row(
            model,
            raw_row,
        )

        pk = row[pk_attname]
        current = existing.get(pk)

        if current is None:
            creates.append(
                model(**row)
            )
            continue

        changed = []

        for attname, value in row.items():
            if attname == pk_attname:
                continue

            if getattr(current, attname) != value:
                changed.append(attname)

        if not changed:
            continue

        if immutable:
            illegal = sorted(
                set(changed) & immutable
            )

            if illegal:
                raise RuntimeError(
                    "Immutable prediction drift "
                    f"for snapshot {pk}: "
                    + ", ".join(illegal)
                )

        for attname in changed:
            setattr(
                current,
                attname,
                row[attname],
            )

            update_field_names.add(
                field_map[attname].name
            )

        updates.append(current)

    if creates:
        model.objects.bulk_create(
            creates,
            batch_size=500,
        )

    if updates:
        model.objects.bulk_update(
            updates,
            fields=sorted(update_field_names),
            batch_size=500,
        )

    return {
        "source": len(rows),
        "created": len(creates),
        "updated": len(updates),
        "unchanged": (
            len(rows)
            - len(creates)
            - len(updates)
        ),
    }


def _reset_sequences():
    models = [
        model
        for _, model in MODEL_ORDER
    ]

    statements = (
        connection.ops.sequence_reset_sql(
            no_style(),
            models,
        )
    )

    with connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(statement)


def import_product_payload(
    payload,
    *,
    dry_run=False,
):
    sections = payload.get(
        "sections",
        {},
    )

    results = {}

    with transaction.atomic():
        for label, model in MODEL_ORDER:
            if label not in sections:
                raise RuntimeError(
                    f"Missing section: {label}"
                )

            results[label] = _sync_section(
                label=label,
                model=model,
                section=sections[label],
            )

        _reset_sequences()

        if dry_run:
            transaction.set_rollback(True)

    return results
