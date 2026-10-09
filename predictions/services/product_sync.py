from __future__ import annotations

import gzip
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from django.core.management.color import no_style
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, transaction
from django.db.models import Q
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
from provider_data.models import ProviderProductProjection


SCHEMA_VERSION = 6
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
        "provider_data.ProviderProductProjection",
        ProviderProductProjection,
    ),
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
    "provider_data.ProviderProductProjection": set(),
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


def _canonical_dependency_sections(matches):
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

    return {
        "football.Tournament": _records(
            "football.Tournament",
            Tournament,
            Tournament.objects.filter(
                pk__in=tournament_ids
            ),
        ),
        "football.Team": _records(
            "football.Team",
            Team,
            Team.objects.filter(pk__in=team_ids),
        ),
        "football.ExternalTournamentId": _records(
            "football.ExternalTournamentId",
            ExternalTournamentId,
            ExternalTournamentId.objects.filter(
                tournament_id__in=tournament_ids,
                provider="api_football",
            ),
        ),
        "football.ExternalTeamId": _records(
            "football.ExternalTeamId",
            ExternalTeamId,
            ExternalTeamId.objects.filter(
                team_id__in=team_ids,
                provider="api_football",
            ),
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
    }


def _empty_section(label, model):
    return _records(
        label,
        model,
        model.objects.none(),
    )


def build_product_payload(
    *,
    past_days=3,
    future_days=14,
    now=None,
):
    now = now or timezone.now()

    window_start = now - timedelta(days=past_days)
    window_end = now + timedelta(days=future_days)

    product_matches = Match.objects.filter(
        start_timestamp__gte=window_start,
        start_timestamp__lt=window_end,
    )

    match_ids = list(
        product_matches.values_list(
            "pk",
            flat=True,
        )
    )

    matches = product_matches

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
            selection_version__in=(
                OfficialPick.SELECTION_VERSION_V1,
                OfficialPick.SELECTION_VERSION_V2,
            ),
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
        **_canonical_dependency_sections(matches),
        "provider_data.ProviderProductProjection": _records(
            "provider_data.ProviderProductProjection",
            ProviderProductProjection,
            ProviderProductProjection.objects.filter(
                match_id__in=match_ids,
                is_current=True,
                source_available_at__lte=now,
                quality_status__in=("accepted", "partial"),
            ),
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


def build_product_context_payload(
    *,
    past_days=3,
    future_days=14,
    history_days=365,
    h2h_limit=5,
    now=None,
):
    now = now or timezone.now()

    window_start = now - timedelta(days=past_days)
    window_end = now + timedelta(days=future_days)

    product_matches = Match.objects.filter(
        start_timestamp__gte=window_start,
        start_timestamp__lt=window_end,
    )

    product_pair_rows = list(
        product_matches.values_list(
            "home_team_id",
            "away_team_id",
        )
    )
    product_team_ids = {
        team_id
        for pair in product_pair_rows
        for team_id in pair
        if team_id is not None
    }
    product_pairs = {
        tuple(sorted(pair))
        for pair in product_pair_rows
        if None not in pair
    }

    history_start = now - timedelta(days=history_days)
    history_match_ids = set(
        Match.objects.filter(
            Q(home_team_id__in=product_team_ids)
            | Q(away_team_id__in=product_team_ids),
            start_timestamp__gte=history_start,
            start_timestamp__lt=now,
            status="finished",
        ).values_list("pk", flat=True)
    )

    # One bounded-cohort query avoids an unrestricted query per product
    # match. We scan finished meetings between current product teams once,
    # deduplicate orientation in Python, and stop retaining rows after the
    # newest h2h_limit meetings for each distinct current pair.
    h2h_match_ids = set()
    h2h_counts = {
        pair: 0
        for pair in product_pairs
    }

    if h2h_limit > 0 and product_pairs:
        h2h_candidates = (
            Match.objects
            .filter(
                home_team_id__in=product_team_ids,
                away_team_id__in=product_team_ids,
                start_timestamp__lt=now,
                status="finished",
            )
            .order_by("-start_timestamp", "-pk")
            .values_list(
                "pk",
                "home_team_id",
                "away_team_id",
            )
        )

        remaining_pairs = len(product_pairs)

        for match_id, home_id, away_id in (
            h2h_candidates.iterator(chunk_size=2000)
        ):
            pair = tuple(sorted((home_id, away_id)))

            if pair not in h2h_counts:
                continue

            if h2h_counts[pair] >= h2h_limit:
                continue

            h2h_match_ids.add(match_id)
            h2h_counts[pair] += 1

            if h2h_counts[pair] == h2h_limit:
                remaining_pairs -= 1

                if remaining_pairs == 0:
                    break

    context_match_ids = history_match_ids | h2h_match_ids
    context_matches = Match.objects.filter(
        pk__in=context_match_ids
    )

    sections = {
        **_canonical_dependency_sections(context_matches),
        "provider_data.ProviderProductProjection": _records(
            "provider_data.ProviderProductProjection",
            ProviderProductProjection,
            ProviderProductProjection.objects.filter(
                match_id__in=context_match_ids,
                is_current=True,
                source_available_at__lte=now,
                quality_status__in=("accepted", "partial"),
            ),
        ),
        "football.RawMatchData": _empty_section(
            "football.RawMatchData",
            RawMatchData,
        ),
        "football.TournamentStandings": _empty_section(
            "football.TournamentStandings",
            TournamentStandings,
        ),
        "predictions.ApiFootballOddsSnapshot": _empty_section(
            "predictions.ApiFootballOddsSnapshot",
            ApiFootballOddsSnapshot,
        ),
        "predictions.MagicscorePredictionSnapshot": _empty_section(
            "predictions.MagicscorePredictionSnapshot",
            MagicscorePredictionSnapshot,
        ),
        "predictions.OfficialPick": _empty_section(
            "predictions.OfficialPick",
            OfficialPick,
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
        "context": {
            "product_team_count": len(product_team_ids),
            "product_pair_count": len(product_pairs),
            "team_history_match_count": len(history_match_ids),
            "h2h_match_count": len(h2h_match_ids),
            "deep_h2h_only_match_count": len(
                h2h_match_ids - history_match_ids
            ),
        },
        "sections": sections,
    }


def build_provider_history_payload(*, start, end, as_of=None):
    """Separate additive historical projection payload; never includes RAW."""
    as_of = as_of or timezone.now()
    matches = Match.objects.filter(
        start_timestamp__gte=start,
        start_timestamp__lt=end,
    )
    match_ids = matches.values_list("pk", flat=True)
    sections = {
        **_canonical_dependency_sections(matches),
        "provider_data.ProviderProductProjection": _records(
            "provider_data.ProviderProductProjection",
            ProviderProductProjection,
            ProviderProductProjection.objects.filter(
                match_id__in=match_ids,
                is_current=True,
                source_available_at__lte=as_of,
                quality_status__in=("accepted", "partial"),
            ),
        ),
    }
    for label, model in MODEL_ORDER:
        sections.setdefault(label, _empty_section(label, model))
    return {
        "schema_version": SCHEMA_VERSION,
        "model_version": MODEL_VERSION,
        "generated_at": as_of,
        "window": {"start": start, "end": end},
        "kind": "provider_history_backfill",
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
    create_rows = []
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
            create_rows.append(row)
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

        # bulk_create applies auto_now/auto_now_add and would otherwise
        # replace source timestamps with import time. Restore those values
        # so importing the same additive payload again is a true no-op.
        managed_timestamp_fields = [
            field
            for field in model._meta.concrete_fields
            if getattr(field, "auto_now", False)
            or getattr(field, "auto_now_add", False)
        ]

        if managed_timestamp_fields:
            for instance, row in zip(creates, create_rows):
                for field in managed_timestamp_fields:
                    setattr(
                        instance,
                        field.attname,
                        row[field.attname],
                    )

            model.objects.bulk_update(
                creates,
                fields=[
                    field.name
                    for field in managed_timestamp_fields
                ],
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
