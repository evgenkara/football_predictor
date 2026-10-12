import json

from django.core.management.base import (
    BaseCommand,
)

from predictions.services.predictability_universe import (
    universe_payload,
)


class Command(BaseCommand):
    help = (
        "Report current outcome-blind "
        "Magicscore Predictability Universe v0.1."
    )

    def add_arguments(
        self,
        parser,
    ):
        parser.add_argument(
            "--json",
            action="store_true",
        )

        parser.add_argument(
            "--top-disagreement",
            type=int,
            default=10,
        )

        parser.add_argument(
            "--limit",
            type=int,
            default=None,
        )

    def handle(
        self,
        *args,
        **options,
    ):
        payload = universe_payload()

        if options[
            "json"
        ]:
            self.stdout.write(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
            )

            return

        summary = payload[
            "summary"
        ]

        counts = summary[
            "counts"
        ]

        coverage = summary[
            "coverage"
        ]

        distributions = summary[
            "distributions"
        ]

        rows = payload[
            "rows"
        ]

        def pct(
            numerator,
            denominator,
        ):
            if not denominator:
                return "n/a"

            return (
                f"{100.0 * numerator / denominator:.2f}%"
            )

        def num(
            value,
            digits=4,
        ):
            if value is None:
                return "n/a"

            return (
                f"{value:.{digits}f}"
            )

        self.stdout.write(
            "=" * 156
        )

        self.stdout.write(
            "MAGICSCORE PREDICTABILITY UNIVERSE v0.1"
        )

        self.stdout.write(
            "=" * 156
        )

        self.stdout.write(
            "OUTCOME-BLIND / RESEARCH ONLY / "
            "NO ROUTER / NO PRODUCT CHANGE / "
            "NO AGGREGATE SCORE"
        )

        self.stdout.write("")

        metadata = summary[
            "metadata"
        ]

        self.stdout.write(
            f"decision_at: "
            f"{metadata['decision_at']}"
        )

        self.stdout.write(
            f"model: "
            f"{metadata['model_version']}"
        )

        self.stdout.write(
            f"product floor: "
            f"confidence>="
            f"{metadata['telegram_min_confidence']} "
            f"odds>="
            f"{metadata['telegram_min_odds']}"
        )

        self.stdout.write("")

        self.stdout.write(
            "UNIVERSE"
        )

        self.stdout.write(
            "confidence candidates: "
            f"{metadata['confidence_candidates']}"
        )

        self.stdout.write(
            "market/odds rejected: "
            f"{metadata['market_rejected']}"
        )

        self.stdout.write(
            f"qualified: "
            f"{counts['qualified']}"
        )

        self.stdout.write(
            f"today: "
            f"{counts['today']}"
        )

        self.stdout.write(
            "future other days: "
            f"{counts['future_other_days']}"
        )

        self.stdout.write(
            f"HC >=0.745: "
            f"{counts['hc_0745']}"
        )

        self.stdout.write(
            f"market aligned: "
            f"{counts['market_aligned']}"
        )

        self.stdout.write(
            f"market opposed: "
            f"{counts['market_opposed']}"
        )

        self.stdout.write(
            "market support rank: "
            f"{summary['market_support_rank']}"
        )

        self.stdout.write("")

        self.stdout.write(
            "EVIDENCE COVERAGE"
        )

        total = counts[
            "qualified"
        ]

        for key in (
            "M16G",
            "M16L",
            "BOTH",
            "M16G_ONLY",
            "M16L_ONLY",
            "NEITHER",
        ):
            value = coverage[
                key
            ]

            self.stdout.write(
                f"{key:<14} "
                f"{value:4d} "
                f"{pct(value, total):>8}"
            )

        self.stdout.write("")

        self.stdout.write(
            "PERMISSIONS / SAFETY"
        )

        self.stdout.write(
            "product permission rows: "
            f"{counts['product_permission_rows']}"
        )

        self.stdout.write(
            "dispositions: "
            f"{summary['dispositions']}"
        )

        self.stdout.write(
            "data quality: "
            f"{summary['data_quality']}"
        )

        self.stdout.write("")

        self.stdout.write(
            "DISTRIBUTIONS"
        )

        header = (
            f"{'METRIC':<32} "
            f"{'N':>5} "
            f"{'MIN':>10} "
            f"{'P10':>10} "
            f"{'P25':>10} "
            f"{'P50':>10} "
            f"{'P75':>10} "
            f"{'P90':>10} "
            f"{'MAX':>10} "
            f"{'MEAN':>10}"
        )

        self.stdout.write(
            header
        )

        self.stdout.write(
            "-" * 156
        )

        for name in (
            "confidence",
            "model_probability",
            "model_margin",
            "odds",
            "raw_implied_probability",
            "market_no_vig_probability",
            "model_market_gap_raw",
            "model_market_gap_no_vig",
            "abs_model_market_gap_no_vig",
            "m16g_fragility",
            "market_support_probability",
            "market_support_margin",
            "market_ha_separation",
            "evidence_model_market_gap",
            "m16l_adverse_move",
        ):
            row = distributions[
                name
            ]

            self.stdout.write(
                f"{name:<32} "
                f"{row['n']:>5} "
                f"{num(row['min']):>10} "
                f"{num(row['p10']):>10} "
                f"{num(row['p25']):>10} "
                f"{num(row['median']):>10} "
                f"{num(row['p75']):>10} "
                f"{num(row['p90']):>10} "
                f"{num(row['max']):>10} "
                f"{num(row['mean']):>10}"
            )

        self.stdout.write("")

        self.stdout.write(
            "CURRENT QUALIFIED MATRIX"
        )

        self.stdout.write(
            (
                f"{'SNAP':>7} "
                f"{'MATCH':>8} "
                f"{'DAY':<10} "
                f"{'PICK':<4} "
                f"{'CONF':>7} "
                f"{'ODDS':>7} "
                f"{'NVIG':>7} "
                f"{'GAP':>8} "
                f"{'|GAP|':>8} "
                f"{'SUPPORT':>8} "
                f"{'RANK':>5} "
                f"{'ALIGN':>6} "
                f"{'SEP':>8} "
                f"{'M16G':>9} "
                f"{'M16L':>9} "
                f"{'BOOKS':>6}"
            )
        )

        self.stdout.write(
            "-" * 156
        )

        display_rows = rows

        if options[
            "limit"
        ] is not None:
            display_rows = (
                display_rows[
                    : max(
                        0,
                        options[
                            "limit"
                        ],
                    )
                ]
            )

        for row in display_rows:

            self.stdout.write(
                f"{row['snapshot_id']:>7} "
                f"{row['match_id']:>8} "
                f"{row['local_match_day']:<10} "
                f"{row['pick']:<4} "
                f"{num(row['confidence'],3):>7} "
                f"{num(row['odds'],3):>7} "
                f"{num(row['market_no_vig_probability'],3):>7} "
                f"{num(row['model_market_gap_no_vig'],3):>8} "
                f"{num(row['abs_model_market_gap_no_vig'],3):>8} "
                f"{num(row['market_support_margin'],3):>8} "
                f"{str(row['market_support_rank']):>5} "
                f"{str(row['market_aligned']):>6} "
                f"{num(row['market_ha_separation'],3):>8} "
                f"{num(row['m16g_fragility'],3):>9} "
                f"{num(row['m16l_adverse_move'],3):>9} "
                f"{str(row['bookmaker_count']):>6}"
            )

        self.stdout.write("")

        self.stdout.write(
            "LARGEST MODEL–MARKET DISAGREEMENT"
        )

        disagreement = [
            row
            for row in rows
            if row[
                "abs_model_market_gap_no_vig"
            ]
            is not None
        ]

        disagreement.sort(
            key=lambda row: (
                -row[
                    "abs_model_market_gap_no_vig"
                ],
                row[
                    "snapshot_id"
                ],
            )
        )

        top_n = max(
            0,
            options[
                "top_disagreement"
            ],
        )

        for row in disagreement[
            :top_n
        ]:

            self.stdout.write(
                f"snapshot={row['snapshot_id']} "
                f"match={row['match_id']} "
                f"pick={row['pick']} "
                f"model={num(row['selected_probability'])} "
                f"market_no_vig="
                f"{num(row['market_no_vig_probability'])} "
                f"gap="
                f"{num(row['model_market_gap_no_vig'])} "
                f"M16G="
                f"{num(row['m16g_fragility'])} "
                f"M16L="
                f"{num(row['m16l_adverse_move'])}"
            )

        self.stdout.write("")

        self.stdout.write(
            "SCIENTIFIC GUARD"
        )

        self.stdout.write(
            "- no results queried"
        )

        self.stdout.write(
            "- no settlement ledger queried"
        )

        self.stdout.write(
            "- no selector threshold fitted"
        )

        self.stdout.write(
            "- no predictability score calculated"
        )

        self.stdout.write(
            "- model-market disagreement is diagnostic only"
        )

        self.stdout.write(
            "- M16G is legacy H/A separation evidence, "
            "not directional pick safety"
        )

        self.stdout.write(
            "- market support margin/rank/alignment "
            "carry selected-pick direction"
        )

        self.stdout.write(
            "- product permissions remain explicit and false"
        )
