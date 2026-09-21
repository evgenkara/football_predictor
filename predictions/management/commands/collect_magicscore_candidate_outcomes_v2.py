"""Collect prospective 1X2 outcome candidates with odds 1.40-3.00."""

import json
from collections import Counter
from pathlib import Path

import numpy as np

from django.core.management.base import (
    BaseCommand,
)

from django.db.models import F
from django.utils import timezone

from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.candidate_outcomes import (
    candidate_band,
    entropy,
    market_rank,
    model_features,
    outcome_margin,
    rebuild_states,
)

from predictions.services.model_arena.candidate_outcomes_v2 import (
    OUTCOME_KEYS,
    load_five_models,
    load_freeze,
    predict_five,
)

from predictions.services.model_arena.prospective_v2 import (
    market_from_snapshot,
    target_from_match,
)


class Command(
    BaseCommand
):
    help = (
        "Collect prospective Candidate Outcome "
        "Dataset v1."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--candidate-root",
            default=(
                "artifacts/model_arena/"
                "candidate_outcome_v2"
            ),
        )

        parser.add_argument(
            "--frozen-v1-root",
            default=(
                "artifacts/model_arena/v1"
            ),
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = (
            Path(
                options[
                    "candidate_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        frozen_root = (
            Path(
                options[
                    "frozen_v1_root"
                ]
            )
            .expanduser()
            .resolve()
        )

        ledger = (
            root
            / "candidates.jsonl"
        )

        freeze, freeze_hash = (
            load_freeze(
                root
            )
        )

        now = timezone.now()

        existing = set()

        if ledger.exists():
            with ledger.open(
                "r",
                encoding="utf-8",
            ) as stream:

                for line in stream:
                    if not line.strip():
                        continue

                    row = json.loads(
                        line
                    )

                    existing.add(
                        (
                            int(
                                row[
                                    "match_id"
                                ]
                            ),
                            int(
                                row[
                                    "outcome"
                                ]
                            ),
                        )
                    )

        snapshots = {}

        qs = (
            ApiFootballOddsSnapshot.objects
            .filter(
                snapshot_label="T24",
                available=True,
                captured_at__lte=now,
                source_updated_at__lte=now,
                kickoff__gt=now,
                captured_at__lt=F(
                    "kickoff"
                ),
                source_updated_at__lt=F(
                    "kickoff"
                ),
            )
            .select_related(
                "match"
            )
            .order_by(
                "match_id",
                "-captured_at",
            )
        )

        for snapshot in qs.iterator(
            chunk_size=1000
        ):
            snapshots.setdefault(
                snapshot.match_id,
                snapshot,
            )

        print("=" * 108)
        print(
            "MAGICSCORE CANDIDATE OUTCOME v2 "
            "— PROSPECTIVE COLLECTOR"
        )
        print("=" * 108)

        print(
            "Collection time:",
            now.isoformat(),
        )

        print(
            "Future snapshots:",
            len(
                snapshots
            ),
        )

        if not snapshots:
            print(
                "No future snapshots."
            )
            return

        print(
            "Rebuilding FP3 + FP4A states..."
        )

        states = rebuild_states(
            now
        )

        print(
            "Finished history:",
            states[
                "history_n"
            ],
        )

        print(
            "Complete FP4A source rows:",
            states[
                "rich_source_n"
            ],
        )

        m2, m3, m4, m5, m6 = (
            load_five_models(
                freeze,
                frozen_root,
            )
        )

        created = []
        reasons = Counter()

        matches_with_candidate = set()

        for (
            match_id,
            snapshot,
        ) in snapshots.items():

            match = snapshot.match

            if (
                match is None
                or match.start_timestamp
                <= now
            ):
                reasons[
                    "already_started"
                ] += 1
                continue

            market = (
                market_from_snapshot(
                    snapshot
                )
            )

            if market is None:
                reasons[
                    "invalid_market"
                ] += 1
                continue

            target = target_from_match(
                match
            )

            probabilities = (
                predict_five(
                    target=target,
                    fp3_state=states[
                        "fp3"
                    ],
                    rich_state=states[
                        "rich"
                    ],
                    m2=m2,
                    m3=m3,
                    m4=m4,
                    m5=m5,
                    m6=m6,
                )
            )

            p2 = probabilities[
                "M2b"
            ]

            p3 = probabilities[
                "M3b"
            ]

            p4 = probabilities[
                "M4"
            ]

            p5 = probabilities[
                "M5"
            ]

            p6 = probabilities[
                "M6"
            ]

            fp3_avg = probabilities[
                "FP3_AVG"
            ]

            rich_avg = probabilities[
                "RICH_AVG"
            ]

            all5_avg = probabilities[
                "ALL5_AVG"
            ]

            m23 = (
                p2 + p3
            ) / 2.0

            lead_hours = (
                (
                    match.start_timestamp
                    - now
                ).total_seconds()
                / 3600.0
            )

            for outcome in (
                0,
                1,
                2,
            ):
                odds = float(
                    market[
                        "odds"
                    ][outcome]
                )

                band = candidate_band(
                    odds
                )

                if band is None:
                    reasons[
                        "outside_odds_range"
                    ] += 1
                    continue

                key = (
                    match.id,
                    outcome,
                )

                if key in existing:
                    reasons[
                        "already_frozen"
                    ] += 1
                    continue

                model = model_features(
                    probabilities={
                        "M2b": p2,
                        "M3b": p3,
                        "M4": p4,
                        "M5": p5,
                        "M6": p6,
                    },
                    outcome=outcome,
                )

                market_p = float(
                    market[
                        "market_p"
                    ][outcome]
                )

                record = {
                    "schema_version": 2,

                    "experiment": (
                        "candidate_outcome_v2"
                    ),

                    "freeze_sha256": (
                        freeze_hash
                    ),

                    "frozen_at": (
                        now.isoformat()
                    ),

                    "match_id": (
                        match.id
                    ),

                    "fixture_id": (
                        snapshot.fixture_id
                    ),

                    "kickoff": (
                        match.start_timestamp
                        .isoformat()
                    ),

                    "hours_to_kickoff": (
                        lead_hours
                    ),

                    "home_team_id": (
                        match.home_team_id
                    ),

                    "away_team_id": (
                        match.away_team_id
                    ),

                    "tournament_id": (
                        match.tournament_id
                    ),

                    "season_id": (
                        match.season_id
                    ),

                    "snapshot_id": (
                        snapshot.id
                    ),

                    "snapshot_captured_at": (
                        snapshot.captured_at
                        .isoformat()
                    ),

                    "snapshot_source_updated_at": (
                        snapshot.source_updated_at
                        .isoformat()
                    ),

                    "outcome": outcome,

                    "outcome_key": (
                        OUTCOME_KEYS[
                            outcome
                        ]
                    ),

                    "odds": odds,
                    "odds_band": band,

                    "market_probability": (
                        market_p
                    ),

                    "market_rank": (
                        market_rank(
                            market[
                                "market_p"
                            ],
                            outcome,
                        )
                    ),

                    "is_market_favorite": (
                        outcome
                        == market[
                            "favorite"
                        ]
                    ),

                    "market_overround": float(
                        market[
                            "overround"
                        ]
                    ),

                    "market_margin_to_top": float(
                        market_p
                        - np.max(
                            np.delete(
                                market[
                                    "market_p"
                                ],
                                outcome,
                            )
                        )
                    ),

                    "m2b_probability": float(
                        p2[
                            outcome
                        ]
                    ),

                    "m3b_probability": float(
                        p3[
                            outcome
                        ]
                    ),

                    "m4_probability": float(
                        p4[
                            outcome
                        ]
                    ),

                    "m5_available": (
                        p5 is not None
                    ),

                    "m5_probability": (
                        float(
                            p5[
                                outcome
                            ]
                        )
                        if p5 is not None
                        else None
                    ),

                    "m2b_argmax": int(
                        np.argmax(
                            p2
                        )
                    ),

                    "m3b_argmax": int(
                        np.argmax(
                            p3
                        )
                    ),

                    "m4_argmax": int(
                        np.argmax(
                            p4
                        )
                    ),

                    "m5_argmax": (
                        int(
                            np.argmax(
                                p5
                            )
                        )
                        if p5 is not None
                        else None
                    ),

                    "m2b_margin_to_top": (
                        outcome_margin(
                            p2,
                            outcome,
                        )
                    ),

                    "m3b_margin_to_top": (
                        outcome_margin(
                            p3,
                            outcome,
                        )
                    ),

                    "m4_margin_to_top": (
                        outcome_margin(
                            p4,
                            outcome,
                        )
                    ),

                    "m5_margin_to_top": (
                        outcome_margin(
                            p5,
                            outcome,
                        )
                        if p5 is not None
                        else None
                    ),

                    "m2b_entropy": (
                        entropy(
                            p2
                        )
                    ),

                    "m3b_entropy": (
                        entropy(
                            p3
                        )
                    ),

                    "m4_entropy": (
                        entropy(
                            p4
                        )
                    ),

                    "m5_entropy": (
                        entropy(
                            p5
                        )
                        if p5 is not None
                        else None
                    ),

                    "m6_available": (
                        p6 is not None
                    ),

                    "m6_probability": (
                        float(
                            p6[outcome]
                        )
                        if p6 is not None
                        else None
                    ),

                    "m6_argmax": (
                        int(
                            np.argmax(p6)
                        )
                        if p6 is not None
                        else None
                    ),

                    "fp3_avg_probability": float(
                        fp3_avg[outcome]
                    ),

                    "rich_avg_probability": (
                        float(
                            rich_avg[outcome]
                        )
                        if rich_avg is not None
                        else None
                    ),

                    "all5_avg_probability": (
                        float(
                            all5_avg[outcome]
                        )
                        if all5_avg is not None
                        else None
                    ),

                    "m2b_m3b_probability": (
                        float(
                            m23[
                                outcome
                            ]
                        )
                    ),

                    "m2b_m3b_consensus": (
                        int(
                            np.argmax(
                                p2
                            )
                        )
                        == int(
                            np.argmax(
                                p3
                            )
                        )
                    ),

                    "candidate_is_m2b_m3b_pick": (
                        int(
                            np.argmax(
                                p2
                            )
                        )
                        == outcome
                        and int(
                            np.argmax(
                                p3
                            )
                        )
                        == outcome
                    ),

                    "model_probability_mean": (
                        model[
                            "model_probability_mean"
                        ]
                    ),

                    "model_probability_min": (
                        model[
                            "model_probability_min"
                        ]
                    ),

                    "model_probability_max": (
                        model[
                            "model_probability_max"
                        ]
                    ),

                    "model_probability_std": (
                        model[
                            "model_probability_std"
                        ]
                    ),

                    "model_probability_range": (
                        model[
                            "model_probability_range"
                        ]
                    ),

                    "model_vote_count": (
                        model[
                            "model_vote_count"
                        ]
                    ),

                    "available_model_count": (
                        model[
                            "available_model_count"
                        ]
                    ),

                    "edge_model_mean": float(
                        model[
                            "model_probability_mean"
                        ]
                        - market_p
                    ),

                    "edge_m2b_m3b": float(
                        m23[
                            outcome
                        ]
                        - market_p
                    ),

                    "abs_model_market_disagreement": (
                        abs(
                            float(
                                model[
                                    "model_probability_mean"
                                ]
                                - market_p
                            )
                        )
                    ),
                }

                created.append(
                    record
                )

                existing.add(
                    key
                )

                matches_with_candidate.add(
                    match.id
                )

        if created:
            with ledger.open(
                "a",
                encoding="utf-8",
            ) as stream:
                for record in created:
                    stream.write(
                        json.dumps(
                            record,
                            sort_keys=True,
                        )
                        + "\n"
                    )

                stream.flush()

        counts = Counter(
            row[
                "odds_band"
            ]
            for row in created
        )

        m5_n = sum(
            row[
                "m5_available"
            ]
            for row in created
        )

        print()
        print(
            "NEW CANDIDATES"
        )
        print("-" * 108)

        print(
            "PRIMARY 1.40-2.49:",
            counts[
                "PRIMARY_140_250"
            ],
        )

        print(
            "SHADOW  2.50-3.00:",
            counts[
                "SHADOW_250_300"
            ],
        )

        print(
            "TOTAL:",
            len(
                created
            ),
        )

        print(
            "UNIQUE MATCHES:",
            len(
                matches_with_candidate
            ),
        )

        print(
            "M5 AVAILABLE:",
            m5_n,
        )

        print()
        print(
            "SCAN REASONS"
        )
        print("-" * 108)

        for reason, n in (
            reasons.most_common()
        ):
            print(
                f"{reason:30s} {n}"
            )

        print()
        print(
            "SAMPLE"
        )
        print("-" * 108)

        for row in created[:30]:
            print(
                f"match={row['match_id']} "
                f"{row['outcome_key']} "
                f"odds={row['odds']:.3f} "
                f"market={row['market_probability']:.3f} "
                f"M23={row['m2b_m3b_probability']:.3f} "
                f"M5="
                + (
                    f"{row['m5_probability']:.3f}"
                    if row[
                        "m5_probability"
                    ] is not None
                    else "n/a"
                )
                + " "
                f"votes={row['model_vote_count']}/"
                f"{row['available_model_count']} "
                f"lead={row['hours_to_kickoff']:.1f}h"
            )

        print()
        print(
            "Ledger:",
            ledger,
        )
