import math
from statistics import mean, median

from django.core.management.base import BaseCommand

from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
)


MODEL_VERSION = "magicscore_1x2_v0.9.1"

# Frozen prospective boundary.
# Snapshots <= 253 are exploratory.
FREEZE_AFTER_SNAPSHOT_ID = 253

MAX_GOALS = 12
MAX_ODDS_AGE_HOURS = 24.0
MIN_COMPONENT_EDGE = 0.05


def poisson_probability(k, lam):
    return math.exp(-lam) * (lam ** k) / math.factorial(k)


def derived_goal_markets(lambda_home, lambda_away):
    matrix = []
    total_probability = 0.0

    for home_goals in range(MAX_GOALS + 1):
        for away_goals in range(MAX_GOALS + 1):
            probability = (
                poisson_probability(home_goals, lambda_home)
                * poisson_probability(away_goals, lambda_away)
            )

            matrix.append(
                (home_goals, away_goals, probability)
            )
            total_probability += probability

    if total_probability <= 0:
        raise ValueError("Invalid Poisson probability mass")

    matrix = [
        (
            home_goals,
            away_goals,
            probability / total_probability,
        )
        for home_goals, away_goals, probability in matrix
    ]

    over_25 = sum(
        probability
        for home_goals, away_goals, probability in matrix
        if home_goals + away_goals >= 3
    )

    btts_yes = sum(
        probability
        for home_goals, away_goals, probability in matrix
        if home_goals > 0 and away_goals > 0
    )

    return {
        "OU25": {
            "Over": over_25,
            "Under": 1.0 - over_25,
        },
        "BTTS": {
            "Yes": btts_yes,
            "No": 1.0 - btts_yes,
        },
    }


def extract_bookmaker_market(snapshot, market):
    rows = []

    for response_block in (snapshot.raw_data or {}).get("response", []):
        for bookmaker in response_block.get("bookmakers", []):
            target_bet = None

            for bet in bookmaker.get("bets", []):
                bet_id = str(bet.get("id"))
                bet_name = bet.get("name", "")

                if market == "OU25":
                    if (
                        bet_id == "5"
                        or bet_name == "Goals Over/Under"
                    ):
                        target_bet = bet
                        break

                elif market == "BTTS":
                    if (
                        bet_id == "8"
                        or bet_name == "Both Teams Score"
                    ):
                        target_bet = bet
                        break

            if target_bet is None:
                continue

            odds = {}

            for value in target_bet.get("values", []):
                raw_side = value.get("value")

                if market == "OU25":
                    if raw_side == "Over 2.5":
                        side = "Over"
                    elif raw_side == "Under 2.5":
                        side = "Under"
                    else:
                        continue

                else:
                    if raw_side not in {"Yes", "No"}:
                        continue
                    side = raw_side

                try:
                    odd = float(value.get("odd"))
                except (TypeError, ValueError):
                    continue

                if odd > 1.0:
                    odds[side] = odd

            required_sides = (
                {"Over", "Under"}
                if market == "OU25"
                else {"Yes", "No"}
            )

            if set(odds) != required_sides:
                continue

            implied = {
                side: 1.0 / odd
                for side, odd in odds.items()
            }

            overround = sum(implied.values())

            if overround <= 0:
                continue

            fair = {
                side: probability / overround
                for side, probability in implied.items()
            }

            rows.append(
                {
                    "bookmaker": (
                        bookmaker.get("name")
                        or str(bookmaker.get("id"))
                    ),
                    "fair": fair,
                    "odds": odds,
                }
            )

    return rows


def market_consensus(bookmakers, sides):
    fair = {
        side: median(
            bookmaker["fair"][side]
            for bookmaker in bookmakers
        )
        for side in sides
    }

    # Separate medians can sum to slightly different from 1.
    total = sum(fair.values())

    fair = {
        side: probability / total
        for side, probability in fair.items()
    }

    median_odds = {
        side: median(
            bookmaker["odds"][side]
            for bookmaker in bookmakers
        )
        for side in sides
    }

    return fair, median_odds


def actual_market_result(snapshot, market):
    if (
        not snapshot.settled
        or snapshot.settlement_status != "SETTLED"
        or snapshot.home_score is None
        or snapshot.away_score is None
    ):
        return None

    if market == "OU25":
        total_goals = snapshot.home_score + snapshot.away_score

        return (
            "Over"
            if total_goals >= 3
            else "Under"
        )

    return (
        "Yes"
        if snapshot.home_score > 0
        and snapshot.away_score > 0
        else "No"
    )


def percentage(value):
    return f"{value:.2%}"


class Command(BaseCommand):
    help = (
        "Report frozen Magicscore Goal Market Consensus v1 "
        "prospective performance."
    )

    def handle(self, *args, **options):
        snapshots = list(
            MagicscorePredictionSnapshot.objects
            .filter(
                model_version=MODEL_VERSION,
                id__gt=FREEZE_AFTER_SNAPSHOT_ID,
            )
            .select_related(
                "match",
                "match__home_team",
                "match__away_team",
                "match__tournament",
            )
            .order_by("id")
        )

        signals = []

        odds_eligible = 0
        stale_odds = 0
        no_odds = 0
        incomplete_market = 0

        for prediction in snapshots:
            odds_snapshot = (
                ApiFootballOddsSnapshot.objects
                .filter(
                    snapshot_label="T24",
                    match_id=prediction.match_id,
                    available=True,
                    captured_at__lte=prediction.generated_at,
                )
                .order_by("-captured_at")
                .first()
            )

            if odds_snapshot is None:
                no_odds += 1
                continue

            odds_age_hours = (
                prediction.generated_at
                - odds_snapshot.captured_at
            ).total_seconds() / 3600.0

            if odds_age_hours > MAX_ODDS_AGE_HOURS:
                stale_odds += 1
                continue

            odds_eligible += 1

            components = {
                "AD": derived_goal_markets(
                    prediction.ad_lambda_home,
                    prediction.ad_lambda_away,
                ),
                "SOS": derived_goal_markets(
                    prediction.sos_lambda_home,
                    prediction.sos_lambda_away,
                ),
            }

            for market, sides in (
                ("OU25", ("Over", "Under")),
                ("BTTS", ("Yes", "No")),
            ):
                bookmakers = extract_bookmaker_market(
                    odds_snapshot,
                    market,
                )

                if not bookmakers:
                    incomplete_market += 1
                    continue

                market_probability, median_odds = (
                    market_consensus(
                        bookmakers,
                        sides,
                    )
                )

                decisions = {}

                for component_name in ("AD", "SOS"):
                    model_probabilities = (
                        components[component_name][market]
                    )

                    edges = {
                        side: (
                            model_probabilities[side]
                            - market_probability[side]
                        )
                        for side in sides
                    }

                    selected_side = max(
                        edges,
                        key=edges.get,
                    )

                    decisions[component_name] = {
                        "side": selected_side,
                        "edge": edges[selected_side],
                        "probability": (
                            model_probabilities[selected_side]
                        ),
                    }

                ad = decisions["AD"]
                sos = decisions["SOS"]

                # Frozen Goal Market Consensus v1 rule.
                if ad["side"] != sos["side"]:
                    continue

                if ad["edge"] < MIN_COMPONENT_EDGE:
                    continue

                if sos["edge"] < MIN_COMPONENT_EDGE:
                    continue

                side = ad["side"]
                actual = actual_market_result(
                    prediction,
                    market,
                )

                settled = actual is not None
                correct = (
                    actual == side
                    if settled
                    else None
                )

                odd = median_odds[side]

                profit = None

                if settled:
                    profit = (
                        odd - 1.0
                        if correct
                        else -1.0
                    )

                signals.append(
                    {
                        "snapshot_id": prediction.id,
                        "match_id": prediction.match_id,
                        "kickoff": prediction.kickoff,
                        "generated_at": prediction.generated_at,
                        "match": (
                            f"{prediction.match.home_team.name} - "
                            f"{prediction.match.away_team.name}"
                        ),
                        "tournament": (
                            prediction.match.tournament.name
                        ),
                        "market": market,
                        "side": side,
                        "ad_probability": ad["probability"],
                        "sos_probability": sos["probability"],
                        "market_probability": (
                            market_probability[side]
                        ),
                        "ad_edge": ad["edge"],
                        "sos_edge": sos["edge"],
                        "min_edge": min(
                            ad["edge"],
                            sos["edge"],
                        ),
                        "odds": odd,
                        "odds_age_hours": odds_age_hours,
                        "bookmakers": len(bookmakers),
                        "settled": settled,
                        "actual": actual,
                        "correct": correct,
                        "profit": profit,
                    }
                )

        self.stdout.write(
            "MAGICSCORE GOAL MARKET CONSENSUS v1"
        )

        self.stdout.write(
            f"freeze after snapshot: "
            f"{FREEZE_AFTER_SNAPSHOT_ID}"
        )

        self.stdout.write(
            f"post-freeze snapshots: {len(snapshots)}"
        )

        self.stdout.write(
            f"with eligible <=24h odds: {odds_eligible}"
        )

        self.stdout.write(
            f"missing pre-prediction odds: {no_odds}"
        )

        self.stdout.write(
            f"stale odds >24h: {stale_odds}"
        )

        self.stdout.write("")

        pending = [
            signal
            for signal in signals
            if not signal["settled"]
        ]

        settled = [
            signal
            for signal in signals
            if signal["settled"]
        ]

        self.stdout.write(
            f"signals: {len(signals)}"
        )
        self.stdout.write(
            f"pending: {len(pending)}"
        )
        self.stdout.write(
            f"settled: {len(settled)}"
        )

        if settled:
            wins = sum(
                bool(signal["correct"])
                for signal in settled
            )

            profit = sum(
                signal["profit"]
                for signal in settled
            )

            self.stdout.write(
                f"overall accuracy: "
                f"{wins}/{len(settled)} "
                f"= {wins / len(settled):.2%}"
            )

            self.stdout.write(
                f"stake: {len(settled):.2f}"
            )

            self.stdout.write(
                f"profit: {profit:+.2f}"
            )

            self.stdout.write(
                f"ROI: "
                f"{profit / len(settled):+.2%}"
            )

        self.stdout.write("")
        self.stdout.write("BY MARKET")

        groups = (
            ("OU25", "Over"),
            ("OU25", "Under"),
            ("BTTS", "Yes"),
            ("BTTS", "No"),
        )

        for market, side in groups:
            group = [
                signal
                for signal in signals
                if signal["market"] == market
                and signal["side"] == side
            ]

            group_settled = [
                signal
                for signal in group
                if signal["settled"]
            ]

            label = (
                f"{market} {side}"
            )

            if not group:
                self.stdout.write(
                    f"{label}: signals=0"
                )
                continue

            avg_min_edge = mean(
                signal["min_edge"]
                for signal in group
            )

            avg_odds = mean(
                signal["odds"]
                for signal in group
            )

            line = (
                f"{label}: "
                f"signals={len(group)} "
                f"pending={len(group) - len(group_settled)} "
                f"settled={len(group_settled)} "
                f"avg_min_edge={avg_min_edge:.2%} "
                f"avg_odds={avg_odds:.3f}"
            )

            if group_settled:
                wins = sum(
                    bool(signal["correct"])
                    for signal in group_settled
                )

                profit = sum(
                    signal["profit"]
                    for signal in group_settled
                )

                line += (
                    f" accuracy="
                    f"{wins / len(group_settled):.2%}"
                    f" ROI="
                    f"{profit / len(group_settled):+.2%}"
                )

            self.stdout.write(line)

        self.stdout.write("")
        self.stdout.write("RECENT SIGNALS")

        for signal in signals[-30:]:
            status = (
                "WIN"
                if signal["settled"] and signal["correct"]
                else "LOSS"
                if signal["settled"]
                else "PENDING"
            )

            self.stdout.write(
                f"snapshot={signal['snapshot_id']} | "
                f"{signal['market']} {signal['side']} | "
                f"min_edge={signal['min_edge']:+.2%} | "
                f"AD={signal['ad_probability']:.2%} "
                f"SOS={signal['sos_probability']:.2%} "
                f"market={signal['market_probability']:.2%} | "
                f"odds={signal['odds']:.2f} | "
                f"{status} | "
                f"{signal['match']}"
            )
