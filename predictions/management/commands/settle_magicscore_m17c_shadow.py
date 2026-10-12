from django.core.management.base import BaseCommand

from predictions.services.model_arena.btts_m13_shadow import (
    ROOT as M13_ROOT,
    SETTLEMENTS as M13_SETTLEMENTS,
    read_jsonl as read_m13_jsonl,
)

from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    ROOT,
    SETTLEMENTS,
    append_jsonl,
    checked_candidates,
    read_jsonl,
    utcnow,
    aware,
    checked_settlements,
)


class Command(BaseCommand):
    help = "Settle prospective M17C candidates from frozen M13U settlements."

    def handle(
        self,
        *args,
        **options,
    ):
        candidates, freeze, digest = (
            checked_candidates()
        )

        existing, quarantined = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
            return_quarantine=True,
        )

        settled_matches = {
            int(
                row[
                    "match_id"
                ]
            )
            for row in (existing + quarantined)
        }

        m13_rows = read_m13_jsonl(
            M13_ROOT
            / M13_SETTLEMENTS
        )

        m13_by_key = {}

        for row in m13_rows:
            key = (
                int(
                    row[
                        "match_id"
                    ]
                ),
                str(
                    row[
                        "outcome"
                    ]
                ),
            )

            if key in m13_by_key:
                raise RuntimeError(
                    f"duplicate M13 settlement key {key}"
                )

            m13_by_key[
                key
            ] = row

        now = utcnow()
        new_rows = []
        pending = 0
        temporal_source_skipped = 0

        for candidate in candidates:
            match_id = int(
                candidate[
                    "match_id"
                ]
            )

            if match_id in settled_matches:
                continue

            key = (
                match_id,
                candidate[
                    "selected_side"
                ],
            )

            source = (
                m13_by_key.get(
                    key
                )
            )

            if source is None:
                pending += 1
                continue

            if (
                source.get(
                    "m13_freeze_sha256"
                )
                != freeze[
                    "m13_freeze_sha256"
                ]
            ):
                raise RuntimeError(
                    f"M13 settlement freeze mismatch {key}"
                )

            if (
                str(
                    source[
                        "outcome"
                    ]
                )
                != candidate[
                    "selected_side"
                ]
            ):
                raise RuntimeError(
                    f"M13 settlement side mismatch {key}"
                )

            # M17C_TEMPORAL_QUARANTINE_V1: validate original M13
            # settlement time, not a fresh copy-time timestamp.
            source_time = aware(source["settled_at"])
            candidate_kickoff = aware(candidate["kickoff"])
            if not (candidate_kickoff <= source_time <= now):
                temporal_source_skipped += 1
                pending += 1
                self.stdout.write(
                    f"TEMPORAL_INVALID M13 source excluded: {match_id}"
                )
                continue

            home_goals = int(
                source[
                    "home_goals"
                ]
            )

            away_goals = int(
                source[
                    "away_goals"
                ]
            )

            actual_side = (
                "YES"
                if (
                    home_goals > 0
                    and away_goals > 0
                )
                else "NO"
            )

            expected_hit = (
                candidate[
                    "selected_side"
                ]
                == actual_side
            )

            source_hit = bool(
                int(
                    source[
                        "hit"
                    ]
                )
            )

            if source_hit != expected_hit:
                raise RuntimeError(
                    f"M13 settlement score/hit mismatch {key}"
                )

            hit = expected_hit

            new_rows.append({
                "experiment": (
                    freeze[
                        "experiment"
                    ]
                ),

                "match_id": (
                    match_id
                ),

                "selected_side": (
                    candidate[
                        "selected_side"
                    ]
                ),

                "home_goals": (
                    home_goals
                ),

                "away_goals": (
                    away_goals
                ),

                "hit": (
                    hit
                ),

                "m13_freeze_sha256": (
                    freeze[
                        "m13_freeze_sha256"
                    ]
                ),

                "m17c_freeze_sha256": (
                    digest
                ),

                "settled_at": (
                    now.isoformat()
                ),
            })

        append_jsonl(
            ROOT
            / SETTLEMENTS,
            new_rows,
        )

        total = checked_settlements(
            candidates=candidates,
            freeze=freeze,
            digest=digest,
        )

        self.stdout.write(
            "MAGICSCORE M17C PROSPECTIVE SETTLE"
        )

        self.stdout.write(
            f"Candidates: {len(candidates)}"
        )

        self.stdout.write(
            f"New settlements: {len(new_rows)}"
        )

        self.stdout.write(
            f"Settled total: {len(total)}"
        )

        self.stdout.write(
            f"Pending: {pending}"
        )
