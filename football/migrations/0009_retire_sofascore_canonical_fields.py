from django.db import migrations, models


SOFASCORE = "sofascore"


IDENTITY_SPECS = (
    ("Team", "ExternalTeamId", "team_id"),
    ("Tournament", "ExternalTournamentId", "tournament_id"),
    ("Season", "ExternalSeasonId", "season_id"),
    ("Match", "ExternalMatchId", "match_id"),
)


def _identity_maps(
    apps,
    schema_editor,
    entity_name,
    external_name,
    foreign_key,
):
    database = schema_editor.connection.alias

    Entity = apps.get_model(
        "football",
        entity_name,
    )
    External = apps.get_model(
        "football",
        external_name,
    )

    direct = {
        entity_id: str(sofascore_id)
        for entity_id, sofascore_id in (
            Entity.objects
            .using(database)
            .exclude(sofascore_id__isnull=True)
            .values_list(
                "pk",
                "sofascore_id",
            )
            .iterator(chunk_size=1000)
        )
    }

    external = {}
    duplicates = []

    for entity_id, external_id in (
        External.objects
        .using(database)
        .filter(provider=SOFASCORE)
        .values_list(
            foreign_key,
            "external_id",
        )
        .iterator(chunk_size=1000)
    ):
        value = str(external_id)

        if entity_id in external:
            duplicates.append(
                (
                    entity_id,
                    external[entity_id],
                    value,
                )
            )
            continue

        external[entity_id] = value

    return direct, external, duplicates


def verify_sofascore_identity(
    apps,
    schema_editor,
):
    """
    Drop the legacy canonical SofaScore columns only when
    External*Id(provider='sofascore') preserves exactly the
    same identity mapping.
    """

    failures = []

    for (
        entity_name,
        external_name,
        foreign_key,
    ) in IDENTITY_SPECS:
        direct, external, duplicates = (
            _identity_maps(
                apps,
                schema_editor,
                entity_name,
                external_name,
                foreign_key,
            )
        )

        direct_ids = set(direct)
        external_ids = set(external)

        missing_external = sorted(
            direct_ids - external_ids
        )
        missing_direct = sorted(
            external_ids - direct_ids
        )

        mismatched = sorted(
            (
                entity_id,
                direct[entity_id],
                external[entity_id],
            )
            for entity_id in (
                direct_ids & external_ids
            )
            if (
                direct[entity_id]
                != external[entity_id]
            )
        )

        if (
            duplicates
            or missing_external
            or missing_direct
            or mismatched
        ):
            samples = {
                "duplicates": duplicates[:5],
                "missing_external":
                    missing_external[:5],
                "missing_direct":
                    missing_direct[:5],
                "mismatched":
                    mismatched[:5],
            }

            failures.append(
                (
                    f"{entity_name}: "
                    f"direct={len(direct)}, "
                    f"external={len(external)}, "
                    f"duplicate_external="
                    f"{len(duplicates)}, "
                    f"missing_external="
                    f"{len(missing_external)}, "
                    f"missing_direct="
                    f"{len(missing_direct)}, "
                    f"mismatched="
                    f"{len(mismatched)}, "
                    f"samples={samples!r}"
                )
            )

    if failures:
        raise RuntimeError(
            "SofaScore canonical-field retirement "
            "preflight failed. No legacy canonical "
            "columns were removed.\n"
            + "\n".join(failures)
        )


def restore_sofascore_identity(
    apps,
    schema_editor,
):
    """
    On rollback the columns are recreated before this
    reverse function runs. Restore them from preserved
    External*Id SofaScore provenance.
    """

    database = schema_editor.connection.alias

    for (
        entity_name,
        external_name,
        foreign_key,
    ) in IDENTITY_SPECS:
        Entity = apps.get_model(
            "football",
            entity_name,
        )
        External = apps.get_model(
            "football",
            external_name,
        )

        seen_entities = set()
        seen_values = set()
        restore_rows = []

        for entity_id, external_id in (
            External.objects
            .using(database)
            .filter(provider=SOFASCORE)
            .values_list(
                foreign_key,
                "external_id",
            )
            .iterator(chunk_size=1000)
        ):
            if entity_id in seen_entities:
                raise RuntimeError(
                    "Cannot restore "
                    f"{entity_name}.sofascore_id: "
                    "multiple SofaScore identities "
                    f"for entity {entity_id}."
                )

            try:
                value = int(external_id)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "Cannot restore "
                    f"{entity_name}.sofascore_id: "
                    f"invalid external_id "
                    f"{external_id!r}."
                ) from exc

            if value in seen_values:
                raise RuntimeError(
                    "Cannot restore "
                    f"{entity_name}.sofascore_id: "
                    "duplicate SofaScore external_id "
                    f"{value}."
                )

            seen_entities.add(entity_id)
            seen_values.add(value)
            restore_rows.append(
                (
                    entity_id,
                    value,
                )
            )

        for entity_id, value in restore_rows:
            updated = (
                Entity.objects
                .using(database)
                .filter(pk=entity_id)
                .update(
                    sofascore_id=value
                )
            )

            if updated != 1:
                raise RuntimeError(
                    "Cannot restore "
                    f"{entity_name}.sofascore_id: "
                    f"entity {entity_id} is missing."
                )


class Migration(migrations.Migration):

    dependencies = [
        (
            "football",
            "0008_tournamentstandings",
        ),
    ]

    operations = [
        migrations.RunPython(
            verify_sofascore_identity,
            restore_sofascore_identity,
        ),
        migrations.RemoveField(
            model_name="match",
            name="sofascore_id",
        ),
        migrations.RemoveField(
            model_name="season",
            name="sofascore_id",
        ),
        migrations.RemoveField(
            model_name="team",
            name="sofascore_id",
        ),
        migrations.RemoveField(
            model_name="tournament",
            name="sofascore_id",
        ),
        migrations.AlterField(
            model_name="rawmatchdata",
            name="provider",
            field=models.CharField(
                choices=[
                    ("sofascore", "SofaScore"),
                    (
                        "api_football",
                        "API-Football",
                    ),
                    ("oddspapi", "OddsPapi"),
                    (
                        "sportmonks",
                        "Sportmonks",
                    ),
                ],
                db_index=True,
                default="api_football",
                max_length=32,
            ),
        ),
    ]
