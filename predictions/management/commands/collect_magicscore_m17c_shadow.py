from collections import defaultdict

from django.core.management.base import BaseCommand

from predictions.services.model_arena.btts_m13 import (
    no_vig,
)

from predictions.services.model_arena.btts_m13_shadow import (
    CANDIDATES as M13_CANDIDATES,
    ROOT as M13_ROOT,
    checked_candidates as checked_m13_candidates,
    load_freeze as load_m13_freeze,
    read_jsonl as read_m13_jsonl,
)

from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
    CANDIDATES,
    EXPERIMENT,
    ROOT,
    append_jsonl,
    checked_candidates,
    utcnow,
)


class Command(BaseCommand):
    help = "Collect prospective M17C BTTS decisiveness candidates."

    def handle(
        self,
        *args,
        **options,
    ):
        existing, freeze, digest = (
            checked_candidates()
        )

        existing_matches = {
            int(
                row[
                    "match_id"
                ]
            )
            for row in existing
        }

        m13_freeze, m13_digest = (
            load_m13_freeze()
        )

        if (
            m13_digest
            != freeze[
                "m13_freeze_sha256"
            ]
        ):
            raise RuntimeError(
                "M13U freeze changed after M17C freeze"
            )

        source_rows = read_m13_jsonl(
            M13_ROOT
            / M13_CANDIDATES
        )

        checked_m13_candidates(
            source_rows,
            m13_digest,
            m13_freeze[
                "frozen_at"
            ],
        )

        by_match = defaultdict(
            dict
        )

        for row in source_rows:
            outcome = str(
                row[
                    "outcome"
                ]
            )

            if outcome in (
                "YES",
                "NO",
            ):
                by_match[
                    int(
                        row[
                            "match_id"
                        ]
                    )
                ][
                    outcome
                ] = row

        now = utcnow()
        new_rows = []
        reasons = defaultdict(
            int
        )

        for match_id in sorted(
            by_match
        ):
            if match_id in existing_matches:
                reasons[
                    "already_candidate"
                ] += 1
                continue

            sides = by_match[
                match_id
            ]

            if set(
                sides
            ) != {
                "YES",
                "NO",
            }:
                reasons[
                    "incomplete_yes_no"
                ] += 1
                continue

            yes = sides[
                "YES"
            ]

            no = sides[
                "NO"
            ]

            if (
                int(
                    yes[
                        "snapshot_id"
                    ]
                )
                != int(
                    no[
                        "snapshot_id"
                    ]
                )
            ):
                reasons[
                    "different_snapshot"
                ] += 1
                continue

            if (
                yes[
                    "scoring_time"
                ]
                != no[
                    "scoring_time"
                ]
            ):
                reasons[
                    "different_scoring_time"
                ] += 1
                continue

            if (
                yes[
                    "kickoff"
                ]
                != no[
                    "kickoff"
                ]
            ):
                reasons[
                    "different_kickoff"
                ] += 1
                continue

            from predictions.services.model_arena.m17c_btts_decisiveness_shadow import (
                aware,
            )

            kickoff = aware(
                yes[
                    "kickoff"
                ]
            )

            if kickoff <= now:
                reasons[
                    "already_started"
                ] += 1
                continue

            p_yes = float(
                yes[
                    "m13u_probability"
                ]
            )

            p_no = float(
                no[
                    "m13u_probability"
                ]
            )

            if p_yes == p_no:
                reasons[
                    "exact_tie"
                ] += 1
                continue

            side = (
                "YES"
                if p_yes > p_no
                else "NO"
            )

            gap = abs(
                p_yes
                - p_no
            )

            risk = (
                1.0
                - gap
            )

            yes_odds = float(
                yes[
                    "odds_yes_median"
                ]
            )

            no_odds = float(
                yes[
                    "odds_no_median"
                ]
            )

            p_market_yes, p_market_no = (
                no_vig(
                    yes_odds,
                    no_odds,
                )
            )

            selected_model = (
                p_yes
                if side == "YES"
                else p_no
            )

            selected_market = (
                p_market_yes
                if side == "YES"
                else p_market_no
            )

            disagreement = (
                selected_model
                - selected_market
            )

            new_rows.append({
                "experiment": EXPERIMENT,

                "match_id": (
                    match_id
                ),

                "kickoff": (
                    yes[
                        "kickoff"
                    ]
                ),

                "selected_side": (
                    side
                ),

                "m13u_probability_yes": (
                    p_yes
                ),

                "m13u_probability_no": (
                    p_no
                ),

                "model_gap": (
                    gap
                ),

                "decisiveness_deficit": (
                    risk
                ),

                "selected_model_probability": (
                    selected_model
                ),

                "market_probability_yes": (
                    p_market_yes
                ),

                "market_probability_no": (
                    p_market_no
                ),

                "selected_market_probability": (
                    selected_market
                ),

                "model_market_disagreement": (
                    disagreement
                ),

                "abs_model_market_disagreement": abs(
                    disagreement
                ),

                "snapshot_id": int(
                    yes[
                        "snapshot_id"
                    ]
                ),

                "scoring_time": (
                    yes[
                        "scoring_time"
                    ]
                ),

                "m13_freeze_sha256": (
                    m13_digest
                ),

                "m17c_freeze_sha256": (
                    digest
                ),

                "candidate_created_at": (
                    now.isoformat()
                ),
            })

            reasons[
                "new_candidate"
            ] += 1

        new_rows.sort(
            key=lambda row: (
                row[
                    "kickoff"
                ],
                row[
                    "match_id"
                ],
            )
        )

        append_jsonl(
            ROOT
            / CANDIDATES,
            new_rows,
        )

        checked, _, _ = (
            checked_candidates()
        )

        self.stdout.write(
            "MAGICSCORE M17C PROSPECTIVE COLLECT"
        )

        self.stdout.write(
            f"New candidates: {len(new_rows)}"
        )

        self.stdout.write(
            f"Candidate total: {len(checked)}"
        )

        self.stdout.write(
            f"Reasons: {dict(reasons)}"
        )
