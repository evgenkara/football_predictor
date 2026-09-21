"""Collect immutable prospective Selection V2 shadow picks."""

import json
from collections import Counter
from pathlib import Path

from django.core.management.base import (
    BaseCommand,
)
from django.db.models import F
from django.utils import timezone

from football.models import Match
from predictions.models import (
    ApiFootballOddsSnapshot,
)

from predictions.services.model_arena.prospective_v2 import (
    evaluate_rules,
    load_freeze,
    load_models,
    market_from_snapshot,
    predict_models,
    rebuild_state,
    target_from_match,
)


class Command(BaseCommand):
    help = (
        "Collect prospective Magicscore "
        "Selection V2 shadow picks."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--root",
            default="artifacts/model_arena/v1",
        )

    def handle(
        self,
        *args,
        **options,
    ):
        root = (
            Path(
                options["root"]
            )
            .expanduser()
            .resolve()
        )

        root.mkdir(
            parents=True,
            exist_ok=True,
        )

        picks_path = (
            root
            / "selection_v2_prospective_picks.jsonl"
        )

        freeze, frozen_at, freeze_hash = (
            load_freeze(
                root
            )
        )

        now = timezone.now()

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            "MAGICSCORE SELECTION V2 "
            "— PROSPECTIVE COLLECTOR"
        )

        self.stdout.write(
            "=" * 100
        )

        self.stdout.write(
            f"Frozen at: {frozen_at.isoformat()}"
        )

        self.stdout.write(
            f"Collection time: {now.isoformat()}"
        )

        # --------------------------------------------------
        # Existing independently-frozen rule/match keys.
        # --------------------------------------------------

        existing = set()

        if picks_path.exists():
            with picks_path.open(
                "r",
                encoding="utf-8",
            ) as stream:

                for line in stream:
                    line = line.strip()

                    if not line:
                        continue

                    row = json.loads(
                        line
                    )

                    existing.add(
                        (
                            row["rule"],
                            int(
                                row["match_id"]
                            ),
                        )
                    )

        # --------------------------------------------------
        # Latest eligible odds snapshot per FUTURE match.
        #
        # The PICK itself must be created after the Selection
        # V2 freeze and before kickoff.  The odds snapshot may
        # have been collected before the freeze, provided that:
        #
        # - the match is still in the future;
        # - the snapshot already existed at collection time;
        # - both captured_at and provider source_updated_at
        #   are strictly before kickoff.
        #
        # This preserves prospective semantics without
        # requiring a brand-new odds snapshot after freeze.
        # --------------------------------------------------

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

        self.stdout.write(
            f"Future strict snapshots: "
            f"{len(snapshots)}"
        )

        if not snapshots:
            self.stdout.write(
                "No eligible future snapshots."
            )
            return

        self.stdout.write(
            "Rebuilding FP3 football state..."
        )

        state, history_n = (
            rebuild_state(
                now
            )
        )

        self.stdout.write(
            f"Known finished history: "
            f"{history_n}"
        )

        m2, m3, m4 = load_models(
            root
        )

        reasons = Counter()

        created = []

        for match_id, snapshot in (
            snapshots.items()
        ):
            match = snapshot.match

            if match is None:
                reasons[
                    "missing_match"
                ] += 1
                continue

            # Absolute safeguard.
            if (
                match.start_timestamp
                <= now
            ):
                reasons[
                    "already_started"
                ] += 1
                continue

            target = target_from_match(
                match
            )

            market = (
                market_from_snapshot(
                    snapshot
                )
            )

            if market is None:
                reasons[
                    "invalid_hda_market"
                ] += 1
                continue

            p2, p3, p4 = (
                predict_models(
                    state=state,
                    target=target,
                    m2=m2,
                    m3=m3,
                    m4=m4,
                )
            )

            if int(
                p2.argmax()
            ) != int(
                p3.argmax()
            ):
                reasons[
                    "model_disagreement"
                ] += 1
                continue

            qualified = (
                evaluate_rules(
                    freeze=freeze,
                    p2=p2,
                    p3=p3,
                    market=market,
                )
            )

            if not qualified:
                reasons[
                    "no_v2_rule"
                ] += 1
                continue

            for candidate in qualified:
                key = (
                    candidate[
                        "rule"
                    ],
                    match.id,
                )

                if key in existing:
                    reasons[
                        "already_frozen"
                    ] += 1
                    continue

                lead_hours = (
                    (
                        match.start_timestamp
                        - now
                    ).total_seconds()
                    / 3600.0
                )

                record = {
                    "schema_version": 1,

                    "experiment": (
                        "selection_v2_prospective"
                    ),

                    "freeze_sha256": (
                        freeze_hash
                    ),

                    "rule": (
                        candidate[
                            "rule"
                        ]
                    ),

                    "role": (
                        candidate[
                            "role"
                        ]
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
                        match.start_timestamp.isoformat()
                    ),

                    "hours_to_kickoff_at_freeze": (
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
                        snapshot.captured_at.isoformat()
                    ),

                    "snapshot_source_updated_at": (
                        snapshot.source_updated_at.isoformat()
                    ),

                    "pick": (
                        candidate[
                            "pick"
                        ]
                    ),

                    "pick_key": (
                        candidate[
                            "pick_key"
                        ]
                    ),

                    "odds": (
                        candidate[
                            "odds"
                        ]
                    ),

                    "min_confidence": (
                        candidate[
                            "min_confidence"
                        ]
                    ),

                    "model_probability": (
                        candidate[
                            "model_probability"
                        ]
                    ),

                    "market_probability": (
                        candidate[
                            "market_probability"
                        ]
                    ),

                    "edge": (
                        candidate[
                            "edge"
                        ]
                    ),

                    "market_overround": (
                        market[
                            "overround"
                        ]
                    ),

                    "odds_h": float(
                        market[
                            "odds"
                        ][0]
                    ),

                    "odds_d": float(
                        market[
                            "odds"
                        ][1]
                    ),

                    "odds_a": float(
                        market[
                            "odds"
                        ][2]
                    ),

                    "m2b_probabilities": [
                        float(x)
                        for x in p2
                    ],

                    "m3b_probabilities": [
                        float(x)
                        for x in p3
                    ],

                    "m4_probabilities": [
                        float(x)
                        for x in p4
                    ],
                }

                created.append(
                    record
                )

                existing.add(
                    key
                )

        if created:
            with picks_path.open(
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

        self.stdout.write("")
        self.stdout.write(
            "NEW FROZEN PICKS"
        )
        self.stdout.write(
            "-" * 100
        )

        counts = Counter(
            row["rule"]
            for row in created
        )

        for rule in (
            "V2_PRIMARY",
            "V2_STRICT",
            "V2_VOLUME",
        ):
            self.stdout.write(
                f"{rule:12s}: "
                f"{counts.get(rule, 0)}"
            )

        self.stdout.write(
            f"TOTAL:        {len(created)}"
        )

        self.stdout.write("")
        self.stdout.write(
            "SCAN REASONS"
        )
        self.stdout.write(
            "-" * 100
        )

        for reason, n in (
            reasons.most_common()
        ):
            self.stdout.write(
                f"{reason:25s} {n}"
            )

        if created:
            self.stdout.write("")
            self.stdout.write(
                "PICKS"
            )
            self.stdout.write(
                "-" * 100
            )

            for row in created:
                self.stdout.write(
                    f"{row['rule']:12s} "
                    f"match={row['match_id']} "
                    f"pick={row['pick_key']} "
                    f"conf={row['min_confidence']:.3f} "
                    f"odds={row['odds']:.3f} "
                    f"edge={row['edge']:+.3f} "
                    f"lead={row['hours_to_kickoff_at_freeze']:.2f}h"
                )

        self.stdout.write("")
        self.stdout.write(
            f"Append-only ledger: {picks_path}"
        )
