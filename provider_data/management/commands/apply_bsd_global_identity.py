from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.dateparse import parse_datetime
from django.utils import timezone

from football.models import Match, Team, Tournament
from provider_data.models import (
    Provider,
    ProviderEntityLink,
    ProviderMatchLink,
)


VERSION = "bsd_global_identity_v3"


class Command(BaseCommand):
    help = (
        "Apply SAFE BSD global identity assignments produced by "
        "resolve_bsd_global_identity. Dry-run by default."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--state-dir",
            default="/var/tmp/magicscore_bsd_identity_v3",
        )

        parser.add_argument(
            "--apply",
            action="store_true",
        )

        parser.add_argument(
            "--batch-size",
            type=int,
            default=1000,
        )

    def handle(self, *args, **options):
        provider = Provider.objects.get(
            slug="bsd_football"
        )

        state_dir = Path(
            options["state_dir"]
        )

        batch_size = max(
            100,
            options["batch_size"],
        )

        apply_changes = options["apply"]

        accepted_files = sorted(
            state_dir.glob(
                "pass_*/accepted.jsonl"
            )
        )

        if not accepted_files:
            raise CommandError(
                f"No accepted files found in {state_dir}"
            )

        print("=" * 120)
        print("BSD GLOBAL IDENTITY — APPLY")
        print("=" * 120)

        # ------------------------------------------------------------------
        # PRE-FLIGHT
        # ------------------------------------------------------------------

        external_seen = set()
        canonical_seen = set()

        assignments = 0
        duplicate_external = 0
        duplicate_canonical = 0

        for path in accepted_files:
            with open(
                path,
                encoding="utf-8",
            ) as fh:
                for line in fh:
                    if not line.strip():
                        continue

                    item = json.loads(line)

                    eid = str(
                        item["external_match_id"]
                    )

                    cid = int(
                        item["canonical_match_id"]
                    )

                    if eid in external_seen:
                        duplicate_external += 1
                    else:
                        external_seen.add(eid)

                    if cid in canonical_seen:
                        duplicate_canonical += 1
                    else:
                        canonical_seen.add(cid)

                    assignments += 1

        print(
            "assignment rows:",
            assignments,
        )
        print(
            "unique external IDs:",
            len(external_seen),
        )
        print(
            "unique canonical IDs:",
            len(canonical_seen),
        )
        print(
            "duplicate external IDs:",
            duplicate_external,
        )
        print(
            "duplicate canonical IDs:",
            duplicate_canonical,
        )

        if duplicate_external:
            raise CommandError(
                "Duplicate BSD external_match_id detected"
            )

        if duplicate_canonical:
            raise CommandError(
                "Canonical collision detected inside assignment set"
            )

        # Canonical Match existence.
        existing_canonical_count = (
            Match.objects
            .filter(
                id__in=canonical_seen
            )
            .count()
        )

        print(
            "canonical matches present:",
            existing_canonical_count,
        )

        if (
            existing_canonical_count
            != len(canonical_seen)
        ):
            raise CommandError(
                "Some canonical Match IDs no longer exist"
            )

        # Existing BSD links.
        existing_links = {
            str(eid): (mid, safe)
            for eid, mid, safe in (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    external_match_id__in=external_seen,
                )
                .values_list(
                    "external_match_id",
                    "match_id",
                    "is_safe",
                )
            )
        }

        already_same = 0
        conflicting_existing = 0

        # Existing canonical claims by OTHER BSD events.
        canonical_claims = {
            mid: str(eid)
            for mid, eid in (
                ProviderMatchLink.objects
                .filter(
                    provider=provider,
                    is_safe=True,
                    match_id__in=canonical_seen,
                )
                .values_list(
                    "match_id",
                    "external_match_id",
                )
            )
        }

        external_to_canonical = {}

        for path in accepted_files:
            with open(
                path,
                encoding="utf-8",
            ) as fh:
                for line in fh:
                    if not line.strip():
                        continue

                    item = json.loads(line)

                    eid = str(
                        item["external_match_id"]
                    )

                    cid = int(
                        item["canonical_match_id"]
                    )

                    external_to_canonical[eid] = cid

                    existing = existing_links.get(
                        eid
                    )

                    if existing:
                        if (
                            existing[0] == cid
                            and existing[1]
                        ):
                            already_same += 1
                        else:
                            conflicting_existing += 1

                    claimant = canonical_claims.get(
                        cid
                    )

                    if (
                        claimant is not None
                        and claimant != eid
                    ):
                        conflicting_existing += 1

        print(
            "already safely applied:",
            already_same,
        )
        print(
            "conflicts with DB:",
            conflicting_existing,
        )

        if conflicting_existing:
            raise CommandError(
                "Existing ProviderMatchLink conflict detected"
            )

        to_insert = (
            assignments
            - already_same
        )

        print(
            "new ProviderMatchLink rows:",
            to_insert,
        )

        if not apply_changes:
            print()
            print(
                "DRY RUN COMPLETE — NO DATABASE WRITES"
            )
            return

        # ------------------------------------------------------------------
        # APPLY MATCH LINKS
        # ------------------------------------------------------------------

        inserted = 0
        skipped = 0

        batch = []

        def flush():
            nonlocal inserted

            if not batch:
                return

            with transaction.atomic():
                ProviderMatchLink.objects.bulk_create(
                    batch,
                    batch_size=batch_size,
                )

            inserted += len(batch)

            print(
                f"ProviderMatchLink inserted: {inserted}"
            )

            batch.clear()

        for path in accepted_files:
            pass_no = int(
                path.parent.name.split("_")[1]
            )

            with open(
                path,
                encoding="utf-8",
            ) as fh:
                for line in fh:
                    if not line.strip():
                        continue

                    item = json.loads(line)

                    eid = str(
                        item["external_match_id"]
                    )

                    cid = int(
                        item["canonical_match_id"]
                    )

                    if eid in existing_links:
                        skipped += 1
                        continue

                    kickoff = parse_datetime(
                        item["source_kickoff"]
                    )

                    resolution_method = (
                        "exact"
                        if pass_no == 1
                        else "provider_id"
                    )

                    batch.append(
                        ProviderMatchLink(
                            provider=provider,
                            match_id=cid,
                            external_match_id=eid,
                            external_home_team_id=str(
                                item.get(
                                    "external_home_team_id"
                                )
                                or ""
                            ),
                            external_away_team_id=str(
                                item.get(
                                    "external_away_team_id"
                                )
                                or ""
                            ),
                            external_tournament_id=str(
                                item.get(
                                    "external_tournament_id"
                                )
                                or ""
                            ),
                            external_home_name=str(
                                item.get(
                                    "external_home_name"
                                )
                                or ""
                            )[:255],
                            external_away_name=str(
                                item.get(
                                    "external_away_name"
                                )
                                or ""
                            )[:255],
                            source_kickoff=kickoff,
                            source_home_score=item.get(
                                "source_home_score"
                            ),
                            source_away_score=item.get(
                                "source_away_score"
                            ),
                            resolution_method=resolution_method,
                            confidence=float(
                                item["direct_score"]
                            ),
                            direct_score=float(
                                item["direct_score"]
                            ),
                            reverse_score=float(
                                item["reverse_score"]
                            ),
                            margin=float(
                                item["margin"]
                            ),
                            kickoff_delta_seconds=int(
                                item[
                                    "kickoff_delta_seconds"
                                ]
                            ),
                            is_safe=True,
                            is_verified=False,
                            evidence={
                                "identity_version": VERSION,
                                "pass": pass_no,
                                "score_match": item.get(
                                    "score_match"
                                ),
                                "id_hits": item.get(
                                    "id_hits"
                                ),
                                "league_match": item.get(
                                    "league_match"
                                ),
                            },
                        )
                    )

                    if len(batch) >= batch_size:
                        flush()

        flush()

        # ------------------------------------------------------------------
        # MARK MATCH ENTITY LINKS ACCEPTED
        # ------------------------------------------------------------------

        match_ct = ContentType.objects.get_for_model(
            Match
        )

        updated_match_entities = 0

        ids = list(external_seen)

        for pos in range(
            0,
            len(ids),
            batch_size,
        ):
            chunk = ids[
                pos:pos + batch_size
            ]

            rows = list(
                ProviderEntityLink.objects
                .filter(
                    provider=provider,
                    entity_type="match",
                    external_id__in=chunk,
                )
            )

            for row in rows:
                cid = external_to_canonical[
                    str(row.external_id)
                ]

                row.canonical_content_type = (
                    match_ct
                )
                row.canonical_object_id = cid
                row.decision = "accepted"
                row.resolution_method = (
                    "provider_id"
                )
                row.confidence = 1.0
                row.is_verified = False
                row.last_seen_at = timezone.now()

                row.evidence = {
                    **(row.evidence or {}),
                    "identity_version": VERSION,
                    "safe": True,
                }

            ProviderEntityLink.objects.bulk_update(
                rows,
                [
                    "canonical_content_type",
                    "canonical_object_id",
                    "decision",
                    "resolution_method",
                    "confidence",
                    "is_verified",
                    "last_seen_at",
                    "evidence",
                ],
                batch_size=batch_size,
            )

            updated_match_entities += len(
                rows
            )

        # ------------------------------------------------------------------
        # DERIVE SAFE TEAM + TOURNAMENT IDENTITY FROM ALL SAFE LINKS
        # ------------------------------------------------------------------

        team_targets = defaultdict(set)
        team_support = defaultdict(int)

        tournament_targets = defaultdict(set)
        tournament_support = defaultdict(int)

        for row in (
            ProviderMatchLink.objects
            .filter(
                provider=provider,
                is_safe=True,
            )
            .values(
                "external_home_team_id",
                "external_away_team_id",
                "external_tournament_id",
                "match__home_team_id",
                "match__away_team_id",
                "match__tournament_id",
            )
            .iterator(
                chunk_size=5000
            )
        ):
            home_ext = str(
                row[
                    "external_home_team_id"
                ]
                or ""
            )

            away_ext = str(
                row[
                    "external_away_team_id"
                ]
                or ""
            )

            league_ext = str(
                row[
                    "external_tournament_id"
                ]
                or ""
            )

            if home_ext:
                team_targets[
                    home_ext
                ].add(
                    row[
                        "match__home_team_id"
                    ]
                )

                team_support[
                    home_ext
                ] += 1

            if away_ext:
                team_targets[
                    away_ext
                ].add(
                    row[
                        "match__away_team_id"
                    ]
                )

                team_support[
                    away_ext
                ] += 1

            if league_ext:
                tournament_targets[
                    league_ext
                ].add(
                    row[
                        "match__tournament_id"
                    ]
                )

                tournament_support[
                    league_ext
                ] += 1

        safe_team_map = {
            ext: next(iter(targets))
            for ext, targets in team_targets.items()
            if len(targets) == 1
        }

        safe_tournament_map = {
            ext: next(iter(targets))
            for ext, targets
            in tournament_targets.items()
            if len(targets) == 1
        }

        team_ct = ContentType.objects.get_for_model(
            Team
        )

        tournament_ct = (
            ContentType.objects.get_for_model(
                Tournament
            )
        )

        def apply_entity_map(
            entity_type,
            mapping,
            support,
            content_type,
        ):
            updated = 0

            ext_ids = list(
                mapping.keys()
            )

            for pos in range(
                0,
                len(ext_ids),
                batch_size,
            ):
                chunk = ext_ids[
                    pos:pos + batch_size
                ]

                rows = list(
                    ProviderEntityLink.objects
                    .filter(
                        provider=provider,
                        entity_type=entity_type,
                        external_id__in=chunk,
                        is_verified=False,
                    )
                )

                # This v3 bulk importer is based on safe match proposals,
                # not the stronger independently verified team-first proof.
                # Never downgrade or replace an existing verified identity.
                for row in rows:
                    ext = str(
                        row.external_id
                    )

                    row.canonical_content_type = (
                        content_type
                    )
                    row.canonical_object_id = (
                        mapping[ext]
                    )
                    row.decision = "accepted"
                    row.resolution_method = (
                        "provider_id"
                    )
                    row.confidence = 1.0
                    row.is_verified = False
                    row.last_seen_at = (
                        timezone.now()
                    )

                    row.evidence = {
                        **(row.evidence or {}),
                        "identity_version": VERSION,
                        "safe_match_support": (
                            support[ext]
                        ),
                    }

                ProviderEntityLink.objects.bulk_update(
                    rows,
                    [
                        "canonical_content_type",
                        "canonical_object_id",
                        "decision",
                        "resolution_method",
                        "confidence",
                        "is_verified",
                        "last_seen_at",
                        "evidence",
                    ],
                    batch_size=batch_size,
                )

                updated += len(rows)

            return updated

        updated_teams = apply_entity_map(
            "team",
            safe_team_map,
            team_support,
            team_ct,
        )

        updated_tournaments = apply_entity_map(
            "tournament",
            safe_tournament_map,
            tournament_support,
            tournament_ct,
        )

        print()
        print("=" * 120)
        print("APPLY COMPLETE")
        print("=" * 120)

        print(
            "ProviderMatchLink inserted:",
            inserted,
        )

        print(
            "already present:",
            skipped,
        )

        print(
            "match entity links accepted:",
            updated_match_entities,
        )

        print(
            "unique team mappings:",
            len(safe_team_map),
        )

        print(
            "team entity links updated:",
            updated_teams,
        )

        print(
            "unique tournament mappings:",
            len(safe_tournament_map),
        )

        print(
            "tournament entity links updated:",
            updated_tournaments,
        )
