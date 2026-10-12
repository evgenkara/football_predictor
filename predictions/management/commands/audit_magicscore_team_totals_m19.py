"""M19 Team Totals — leakage-safe real-market audit."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import gzip
import json
import math

import numpy as np

from django.core.management.base import (
    BaseCommand,
    CommandError,
)

from football.models import Match

from predictions.services.model_arena.models.context_features import (
    ContextFeatureState,
)
from predictions.services.model_arena.models.poisson_context import (
    predict_lambdas,
)
from predictions.services.model_arena.post_holdout import (
    build_post_holdout_targets,
)
from predictions.services.model_arena.prospective_v2 import (
    load_verified_model,
)
from predictions.services.model_arena.team_totals_m19 import (
    evaluate_team_total,
    settle_team_total,
    team_total_state_probabilities,
)


ROOT = Path(
    "artifacts/model_arena/team_totals_m19_v1"
)

INVENTORY = Path(
    "artifacts/model_arena/market_universe_audit_v1/"
    "normalized_market_inventory.jsonl.gz"
)

MODEL = Path(
    "artifacts/model_arena/v1/models/"
    "m2b_poisson_context/models.joblib"
)

MANIFEST = Path(
    "artifacts/model_arena/v1/models/"
    "m2b_poisson_context/manifest.json"
)

TARGET_LINES = {
    0.5,
    1.0,
    1.5,
    2.0,
    2.5,
}

PRIMARY_MIN = 1.40
PRIMARY_MAX = 2.50

EV_BUCKETS = (
    ("EV_LT_M10", float("-inf"), -0.10),
    ("EV_M10_M05", -0.10, -0.05),
    ("EV_M05_0", -0.05, 0.00),
    ("EV_0_02", 0.00, 0.02),
    ("EV_02_05", 0.02, 0.05),
    ("EV_05_10", 0.05, 0.10),
    ("EV_10_PLUS", 0.10, float("inf")),
)

POLICIES = (
    ("BEST_ALL", None),
    ("EV00", 0.00),
    ("EV02", 0.02),
    ("EV05", 0.05),
    ("EV10", 0.10),
)


def parse_kickoff(value):
    return datetime.fromisoformat(
        str(value).replace(
            "Z",
            "+00:00",
        )
    )


def parse_outcome(value):
    value = str(value)

    if value.startswith("HOME_"):
        return (
            "HOME",
            value.removeprefix("HOME_"),
        )

    if value.startswith("AWAY_"):
        return (
            "AWAY",
            value.removeprefix("AWAY_"),
        )

    raise ValueError(
        f"Unexpected Team Totals outcome: {value}"
    )


def load_paired_inventory():
    if not INVENTORY.exists():
        raise CommandError(
            f"Missing inventory: {INVENTORY}"
        )

    rows = []

    with gzip.open(
        INVENTORY,
        "rt",
        encoding="utf-8",
    ) as stream:
        for line in stream:
            row = json.loads(line)

            if (
                row.get("market_family")
                != "TEAM_TOTALS"
            ):
                continue

            if not row.get(
                "pre_match_valid",
                False,
            ):
                continue

            try:
                market_line = float(
                    row["line"]
                )
                odds = float(
                    row["median_odds"]
                )
                match_id = int(
                    row["match_id"]
                )
            except (
                KeyError,
                TypeError,
                ValueError,
            ):
                continue

            if market_line not in TARGET_LINES:
                continue

            if not (
                PRIMARY_MIN
                <= odds
                < PRIMARY_MAX
            ):
                continue

            try:
                team, side = parse_outcome(
                    row["outcome"]
                )
            except ValueError:
                continue

            if side not in {
                "OVER",
                "UNDER",
            }:
                continue

            row = dict(row)

            row["match_id"] = match_id
            row["line"] = market_line
            row["median_odds"] = odds
            row["team"] = team
            row["side"] = side

            rows.append(row)

    finished_scores = {
        int(match_id): (
            int(home_score),
            int(away_score),
        )
        for (
            match_id,
            home_score,
            away_score,
        ) in Match.objects.filter(
            id__in={
                row["match_id"]
                for row in rows
            },
            status="finished",
            home_score__isnull=False,
            away_score__isnull=False,
        ).values_list(
            "id",
            "home_score",
            "away_score",
        )
    }

    rows = [
        row
        for row in rows
        if row["match_id"]
        in finished_scores
    ]

    groups = defaultdict(dict)

    for row in rows:
        key = (
            row["match_id"],
            row["team"],
            row["line"],
        )

        if row["side"] in groups[key]:
            raise CommandError(
                "Duplicate Team Totals side: "
                f"{key} {row['side']}"
            )

        groups[key][
            row["side"]
        ] = row

    complete = {
        key: sides
        for key, sides in groups.items()
        if set(sides) == {
            "OVER",
            "UNDER",
        }
    }

    paired_rows = []

    for key in sorted(
        complete
    ):
        sides = complete[key]

        paired_rows.append(
            sides["OVER"]
        )
        paired_rows.append(
            sides["UNDER"]
        )

    return (
        paired_rows,
        complete,
        finished_scores,
        len(groups),
    )


def replay_m2b(
    *,
    model,
    match_ids,
    max_kickoff,
):
    as_of = (
        max_kickoff
        + timedelta(
            microseconds=1
        )
    )

    targets = sorted(
        build_post_holdout_targets(
            as_of
        ),
        key=lambda target: (
            target.kickoff,
            target.match_id,
        ),
    )

    selected_ids = set(
        match_ids
    )

    state = ContextFeatureState()

    predictions = {}

    index = 0

    while index < len(targets):
        kickoff = targets[
            index
        ].kickoff

        batch = []

        while (
            index < len(targets)
            and targets[index].kickoff
            == kickoff
        ):
            batch.append(
                targets[index]
            )
            index += 1

        selected = [
            target
            for target in batch
            if target.match_id
            in selected_ids
        ]

        if selected:
            features = np.asarray(
                [
                    state.build(
                        target
                    )
                    for target in selected
                ],
                dtype=float,
            )

            if np.any(
                np.isinf(features)
            ):
                raise CommandError(
                    "Infinite FP3 feature"
                )

            lambda_home, lambda_away = (
                predict_lambdas(
                    model,
                    features,
                )
            )

            for (
                target,
                lh,
                la,
            ) in zip(
                selected,
                lambda_home,
                lambda_away,
            ):
                predictions[
                    target.match_id
                ] = (
                    float(lh),
                    float(la),
                )

        # Same-kickoff safety:
        # results enter state only after every
        # feature row at this kickoff was built.
        for target in batch:
            state.update(
                target
            )

    missing = (
        selected_ids
        - set(predictions)
    )

    if missing:
        raise CommandError(
            "Missing M2b predictions for "
            f"{len(missing)} matches; "
            f"first={sorted(missing)[:10]}"
        )

    return predictions


def ev_bucket(value):
    for (
        name,
        lower,
        upper,
    ) in EV_BUCKETS:
        if (
            lower
            <= value
            < upper
        ):
            return name

    raise RuntimeError(
        f"Unbucketed EV: {value}"
    )


def summarize(rows):
    if not rows:
        return {
            "n": 0,
            "matches": 0,
            "pairs": 0,
            "pred_ev": None,
            "roi": None,
            "gap": None,
            "odds": None,
            "push_rate": None,
        }

    return {
        "n": len(rows),
        "matches": len(
            {
                row["match_id"]
                for row in rows
            }
        ),
        "pairs": len(
            {
                (
                    row["match_id"],
                    row["team"],
                    row["line"],
                )
                for row in rows
            }
        ),
        "pred_ev": float(
            np.mean(
                [
                    row["predicted_ev"]
                    for row in rows
                ]
            )
        ),
        "roi": float(
            np.mean(
                [
                    row[
                        "actual_profit_units"
                    ]
                    for row in rows
                ]
            )
        ),
        "gap": float(
            np.mean(
                [
                    row[
                        "actual_profit_units"
                    ]
                    - row[
                        "predicted_ev"
                    ]
                    for row in rows
                ]
            )
        ),
        "odds": float(
            np.mean(
                [
                    row["median_odds"]
                    for row in rows
                ]
            )
        ),
        "push_rate": float(
            np.mean(
                [
                    row[
                        "actual_result"
                    ]
                    == "PUSH"
                    for row in rows
                ]
            )
        ),
    }


def best_per_match(rows):
    grouped = defaultdict(
        list
    )

    for row in rows:
        grouped[
            row["match_id"]
        ].append(row)

    selected = []

    for match_id in sorted(
        grouped
    ):
        items = sorted(
            grouped[
                match_id
            ],
            key=lambda row: (
                -row[
                    "predicted_ev"
                ],
                -int(
                    row[
                        "bookmaker_count"
                    ]
                ),
                row["line"],
                row["outcome"],
            ),
        )

        selected.append(
            items[0]
        )

    return selected


def binary_logloss(
    probabilities,
    actual,
):
    p = np.clip(
        np.asarray(
            probabilities,
            dtype=float,
        ),
        1e-15,
        1.0 - 1e-15,
    )

    y = np.asarray(
        actual,
        dtype=float,
    )

    return float(
        -np.mean(
            y * np.log(p)
            + (1.0 - y)
            * np.log(
                1.0 - p
            )
        )
    )


def binary_brier(
    probabilities,
    actual,
):
    p = np.asarray(
        probabilities,
        dtype=float,
    )

    y = np.asarray(
        actual,
        dtype=float,
    )

    return float(
        np.mean(
            (
                p - y
            ) ** 2
        )
    )


def pct(value):
    if value is None:
        return "n/a"

    return (
        f"{100.0 * value:+.2f}%"
    )


class Command(BaseCommand):
    help = (
        "Run leakage-safe M19 Team Totals "
        "real-market audit."
    )

    def handle(
        self,
        *args,
        **options,
    ):
        (
            inventory_rows,
            complete_pairs,
            finished_scores,
            all_pair_groups,
        ) = load_paired_inventory()

        if not inventory_rows:
            raise CommandError(
                "No M19 paired PRIMARY rows"
            )

        match_ids = {
            row["match_id"]
            for row in inventory_rows
        }

        max_kickoff = max(
            parse_kickoff(
                row["kickoff"]
            )
            for row in inventory_rows
        )

        self.stdout.write(
            "Loading verified frozen M2b..."
        )

        model = load_verified_model(
            MODEL,
            MANIFEST,
        )

        self.stdout.write(
            "Replaying FP3 chronology "
            "with same-kickoff safety..."
        )

        lambdas = replay_m2b(
            model=model,
            match_ids=match_ids,
            max_kickoff=max_kickoff,
        )

        self.stdout.write(
            "Valuing Team Totals quotes..."
        )

        evaluated = []

        for row in inventory_rows:
            match_id = row[
                "match_id"
            ]

            (
                lambda_home,
                lambda_away,
            ) = lambdas[
                match_id
            ]

            evaluation = (
                evaluate_team_total(
                    lambda_home=(
                        lambda_home
                    ),
                    lambda_away=(
                        lambda_away
                    ),
                    outcome=row[
                        "outcome"
                    ],
                    line=row["line"],
                    decimal_odds=row[
                        "median_odds"
                    ],
                )
            )

            (
                home_goals,
                away_goals,
            ) = finished_scores[
                match_id
            ]

            settlement = (
                settle_team_total(
                    outcome=row[
                        "outcome"
                    ],
                    line=row["line"],
                    home_goals=home_goals,
                    away_goals=away_goals,
                    decimal_odds=row[
                        "median_odds"
                    ],
                )
            )

            result = dict(
                row
            )

            result.update(
                {
                    "m2b_lambda_home": (
                        lambda_home
                    ),
                    "m2b_lambda_away": (
                        lambda_away
                    ),
                    "lambda_team": (
                        evaluation.lambda_team
                    ),
                    "p_win": (
                        evaluation.p_win
                    ),
                    "p_push": (
                        evaluation.p_push
                    ),
                    "p_loss": (
                        evaluation.p_loss
                    ),
                    "fair_odds": (
                        evaluation.fair_odds
                    ),
                    "predicted_ev": (
                        evaluation
                        .expected_profit_units
                    ),
                    "home_goals": (
                        home_goals
                    ),
                    "away_goals": (
                        away_goals
                    ),
                    "actual_result": (
                        settlement.result
                    ),
                    "actual_profit_units": (
                        settlement
                        .profit_units
                    ),
                }
            )

            evaluated.append(
                result
            )

        # =====================================================
        # Market no-vig benchmark.
        #
        # On integer lines, normalized inverse odds estimate
        # P(OVER | decisive) because both sides PUSH together.
        # Therefore proper scores exclude PUSH observations.
        # =====================================================

        by_pair = defaultdict(
            dict
        )

        for row in evaluated:
            key = (
                row["match_id"],
                row["team"],
                row["line"],
            )

            by_pair[key][
                row["side"]
            ] = row

        benchmark_rows = []

        for (
            key,
            sides,
        ) in sorted(
            by_pair.items()
        ):
            if set(sides) != {
                "OVER",
                "UNDER",
            }:
                raise CommandError(
                    f"Broken complete pair: {key}"
                )

            over = sides[
                "OVER"
            ]
            under = sides[
                "UNDER"
            ]

            inverse_over = (
                1.0
                / over[
                    "median_odds"
                ]
            )

            inverse_under = (
                1.0
                / under[
                    "median_odds"
                ]
            )

            inverse_sum = (
                inverse_over
                + inverse_under
            )

            market_over = (
                inverse_over
                / inverse_sum
            )

            model_over_states = (
                team_total_state_probabilities(
                    lambda_home=over[
                        "m2b_lambda_home"
                    ],
                    lambda_away=over[
                        "m2b_lambda_away"
                    ],
                    outcome=over[
                        "outcome"
                    ],
                    line=over[
                        "line"
                    ],
                )
            )

            decisive_mass = (
                model_over_states[
                    "WIN"
                ]
                + model_over_states[
                    "LOSS"
                ]
            )

            if decisive_mass <= 0.0:
                raise CommandError(
                    "Zero decisive model mass"
                )

            model_over = (
                model_over_states[
                    "WIN"
                ]
                / decisive_mass
            )

            actual = None

            if over[
                "actual_result"
            ] == "WIN":
                actual = 1

            elif over[
                "actual_result"
            ] == "LOSS":
                actual = 0

            elif over[
                "actual_result"
            ] != "PUSH":
                raise CommandError(
                    "Unexpected pair settlement"
                )

            benchmark_rows.append(
                {
                    "match_id": key[0],
                    "team": key[1],
                    "line": key[2],
                    "market_over": (
                        market_over
                    ),
                    "model_over": (
                        model_over
                    ),
                    "actual_over": (
                        actual
                    ),
                    "push": (
                        actual is None
                    ),
                    "overround": (
                        inverse_sum
                    ),
                }
            )

        decisive = [
            row
            for row in benchmark_rows
            if not row[
                "push"
            ]
        ]

        actual = [
            row["actual_over"]
            for row in decisive
        ]

        model_prob = [
            row["model_over"]
            for row in decisive
        ]

        market_prob = [
            row["market_over"]
            for row in decisive
        ]

        model_ll = binary_logloss(
            model_prob,
            actual,
        )

        market_ll = binary_logloss(
            market_prob,
            actual,
        )

        model_br = binary_brier(
            model_prob,
            actual,
        )

        market_br = binary_brier(
            market_prob,
            actual,
        )

        # =====================================================
        # EV buckets
        # =====================================================

        buckets = defaultdict(
            list
        )

        for row in evaluated:
            buckets[
                ev_bucket(
                    row[
                        "predicted_ev"
                    ]
                )
            ].append(
                row
            )

        # =====================================================
        # One decision per match
        # =====================================================

        best = best_per_match(
            evaluated
        )

        policies = {}

        for (
            name,
            floor,
        ) in POLICIES:
            if floor is None:
                selected = best
            else:
                selected = [
                    row
                    for row in best
                    if row[
                        "predicted_ev"
                    ]
                    >= floor
                ]

            policies[
                name
            ] = summarize(
                selected
            )

        # =====================================================
        # Line/team/depth diagnostics
        # =====================================================

        line_groups = defaultdict(
            list
        )

        team_groups = defaultdict(
            list
        )

        depth_groups = defaultdict(
            list
        )

        for row in evaluated:
            line_groups[
                row["line"]
            ].append(row)

            team_groups[
                row["team"]
            ].append(row)

            books = int(
                row[
                    "bookmaker_count"
                ]
            )

            if books == 1:
                depth = "1"
            elif books == 2:
                depth = "2"
            elif books <= 4:
                depth = "3-4"
            else:
                depth = "5+"

            depth_groups[
                depth
            ].append(row)

        # =====================================================
        # Render
        # =====================================================

        lines = [
            "=" * 118,
            (
                "MAGICSCORE M19 TEAM TOTALS "
                "— REAL MARKET AUDIT"
            ),
            "=" * 118,
            "",
            "RESEARCH ONLY — NO PROSPECTIVE FREEZE",
            "",
            (
                "Universe: HOME/AWAY Team Totals "
                "0.5 / 1.0 / 1.5 / 2.0 / 2.5"
            ),
            (
                "PRIMARY: 1.40 <= median odds < 2.50; "
                "complete OVER/UNDER pairs only"
            ),
            (
                "M2b replay: chronological, "
                "same-kickoff safe"
            ),
            "",
            (
                f"Primary pair groups before completeness: "
                f"{all_pair_groups}"
            ),
            (
                f"Complete pairs: "
                f"{len(complete_pairs)}"
            ),
            (
                f"Evaluated rows: "
                f"{len(evaluated)}"
            ),
            (
                f"Evaluated matches: "
                f"{len(match_ids)}"
            ),
            "",
            "MARKET VS M2B — DECISIVE OUTCOMES ONLY",
            (
                "Normalized inverse O/U odds are interpreted "
                "as no-vig P(OVER | non-push)."
            ),
            (
                f"Pairs total: {len(benchmark_rows)} | "
                f"decisive: {len(decisive)} | "
                f"pushes: "
                f"{len(benchmark_rows)-len(decisive)} "
                f"({100*(len(benchmark_rows)-len(decisive))/len(benchmark_rows):.2f}%)"
            ),
            "",
            (
                f"{'MODEL':<12}"
                f"{'LOGLOSS':>14}"
                f"{'BRIER':>14}"
            ),
            "-" * 118,
            (
                f"{'M2B':<12}"
                f"{model_ll:>14.8f}"
                f"{model_br:>14.8f}"
            ),
            (
                f"{'MARKET':<12}"
                f"{market_ll:>14.8f}"
                f"{market_br:>14.8f}"
            ),
            (
                f"{'M2B-MKT':<12}"
                f"{model_ll-market_ll:>+14.8f}"
                f"{model_br-market_br:>+14.8f}"
            ),
            "",
            (
                "Mean market inverse-odds sum "
                f"(overround proxy): "
                f"{np.mean([r['overround'] for r in benchmark_rows]):.6f}"
            ),
            "",
            "ALL QUOTES — PREDICTED EV BUCKETS",
            (
                f"{'GROUP':<16}"
                f"{'N':>8}"
                f"{'MATCH':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
                f"{'ODDS':>8}"
                f"{'PUSH':>9}"
            ),
            "-" * 118,
        ]

        bucket_payload = {}

        for (
            name,
            _lower,
            _upper,
        ) in EV_BUCKETS:
            item = summarize(
                buckets.get(
                    name,
                    [],
                )
            )

            bucket_payload[
                name
            ] = item

            lines.append(
                f"{name:<16}"
                f"{item['n']:>8d}"
                f"{item['matches']:>8d}"
                f"{pct(item['pred_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
                f"{(item['odds'] or 0):>8.3f}"
                f"{pct(item['push_rate']):>9}"
            )

        lines += [
            "",
            "ONE DECISION PER MATCH — MAX POISSON EV",
            (
                f"{'POLICY':<12}"
                f"{'N':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
                f"{'ODDS':>8}"
                f"{'PUSH':>9}"
            ),
            "-" * 118,
        ]

        for (
            name,
            _floor,
        ) in POLICIES:
            item = policies[
                name
            ]

            lines.append(
                f"{name:<12}"
                f"{item['n']:>8d}"
                f"{pct(item['pred_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
                f"{(item['odds'] or 0):>8.3f}"
                f"{pct(item['push_rate']):>9}"
            )

        lines += [
            "",
            "ALL QUOTES — LINE",
            (
                f"{'LINE':<10}"
                f"{'N':>8}"
                f"{'MATCH':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
            ),
            "-" * 118,
        ]

        line_payload = {}

        for line in sorted(
            line_groups
        ):
            item = summarize(
                line_groups[
                    line
                ]
            )

            line_payload[
                str(line)
            ] = item

            lines.append(
                f"{line:<10.1f}"
                f"{item['n']:>8d}"
                f"{item['matches']:>8d}"
                f"{pct(item['pred_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
            )

        lines += [
            "",
            "ALL QUOTES — TEAM",
            (
                f"{'TEAM':<10}"
                f"{'N':>8}"
                f"{'MATCH':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
            ),
            "-" * 118,
        ]

        team_payload = {}

        for team in (
            "HOME",
            "AWAY",
        ):
            item = summarize(
                team_groups.get(
                    team,
                    [],
                )
            )

            team_payload[
                team
            ] = item

            lines.append(
                f"{team:<10}"
                f"{item['n']:>8d}"
                f"{item['matches']:>8d}"
                f"{pct(item['pred_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
            )

        lines += [
            "",
            "ALL QUOTES — BOOKMAKER DEPTH",
            (
                f"{'BOOKS':<10}"
                f"{'N':>8}"
                f"{'MATCH':>8}"
                f"{'PRED_EV':>11}"
                f"{'ROI':>11}"
                f"{'GAP':>11}"
            ),
            "-" * 118,
        ]

        depth_payload = {}

        for depth in (
            "1",
            "2",
            "3-4",
            "5+",
        ):
            item = summarize(
                depth_groups.get(
                    depth,
                    [],
                )
            )

            depth_payload[
                depth
            ] = item

            lines.append(
                f"{depth:<10}"
                f"{item['n']:>8d}"
                f"{item['matches']:>8d}"
                f"{pct(item['pred_ev']):>11}"
                f"{pct(item['roi']):>11}"
                f"{pct(item['gap']):>11}"
            )

        lines += [
            "",
            "INTERPRETATION GATES",
            (
                "1. Proper scoring: does M2b beat MARKET "
                "on unseen decisive Team Totals?"
            ),
            (
                "2. Ranking: does actual ROI improve "
                "as predicted EV increases?"
            ),
            (
                "3. Selection: do EV02/EV05/EV10 improve "
                "over BEST_ALL?"
            ),
            (
                "4. Quote-level N is correlated; "
                "one-decision-per-match is the stronger signal."
            ),
            "=" * 118,
        ]

        report = (
            "\n".join(
                lines
            )
            + "\n"
        )

        ROOT.mkdir(
            parents=True,
            exist_ok=True,
        )

        report_path = (
            ROOT
            / "audit.txt"
        )

        json_path = (
            ROOT
            / "audit.json"
        )

        rows_path = (
            ROOT
            / "evaluated_candidates.jsonl.gz"
        )

        benchmark_path = (
            ROOT
            / "market_benchmark.jsonl.gz"
        )

        report_path.write_text(
            report,
            encoding="utf-8",
        )

        with gzip.open(
            rows_path,
            "wt",
            encoding="utf-8",
        ) as stream:
            for row in evaluated:
                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(
                            ",",
                            ":",
                        ),
                        allow_nan=False,
                    )
                    + "\n"
                )

        with gzip.open(
            benchmark_path,
            "wt",
            encoding="utf-8",
        ) as stream:
            for row in benchmark_rows:
                stream.write(
                    json.dumps(
                        row,
                        sort_keys=True,
                        separators=(
                            ",",
                            ":",
                        ),
                        allow_nan=False,
                    )
                    + "\n"
                )

        payload = {
            "experiment": (
                "team_totals_m19_v1"
            ),
            "research_only": True,
            "prospective_freeze": False,
            "target_lines": sorted(
                TARGET_LINES
            ),
            "primary_odds": {
                "min_inclusive": (
                    PRIMARY_MIN
                ),
                "max_exclusive": (
                    PRIMARY_MAX
                ),
            },
            "complete_pairs": len(
                complete_pairs
            ),
            "evaluated_rows": len(
                evaluated
            ),
            "evaluated_matches": len(
                match_ids
            ),
            "market_benchmark": {
                "pairs": len(
                    benchmark_rows
                ),
                "decisive": len(
                    decisive
                ),
                "pushes": (
                    len(
                        benchmark_rows
                    )
                    - len(decisive)
                ),
                "m2b_logloss": (
                    model_ll
                ),
                "market_logloss": (
                    market_ll
                ),
                "m2b_brier": (
                    model_br
                ),
                "market_brier": (
                    market_br
                ),
            },
            "ev_buckets": (
                bucket_payload
            ),
            "policies": policies,
            "by_line": (
                line_payload
            ),
            "by_team": (
                team_payload
            ),
            "by_bookmaker_depth": (
                depth_payload
            ),
        }

        json_path.write_text(
            json.dumps(
                payload,
                indent=2,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )

        self.stdout.write(
            report
        )

        self.stdout.write(
            f"JSON: {json_path}"
        )

        self.stdout.write(
            f"Rows: {rows_path}"
        )

        self.stdout.write(
            f"Benchmark: {benchmark_path}"
        )
