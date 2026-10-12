import unittest

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from .market import Quote, consensus


NOW = datetime(
    2026, 10, 11, 10,
    tzinfo=timezone.utc,
)


def q(book, side, odd, **changes):
    data = dict(
        match_id=42,
        source="API",
        bookmaker_id=book,
        snapshot_id="s1",
        market="OU25",
        period="FT",
        line="2.5",
        outcome=side,
        odd=odd,
        available_at=NOW - timedelta(minutes=10),
        identity_verified=True,
    )
    data.update(changes)
    return Quote(**data)


class MarketContractTest(unittest.TestCase):

    def setUp(self):
        self.good = [
            q("a", "OVER", 2.0),
            q("a", "UNDER", 1.8),
            q("b", "OVER", 2.2),
            q("b", "UNDER", 1.7),
        ]

    def calc(self, rows):
        return consensus(
            rows,
            match_id=42,
            market="OU25",
            as_of=NOW,
        )

    def test_complete_books(self):
        result = self.calc(self.good)
        self.assertEqual(result.bookmaker_count, 2)
        self.assertAlmostEqual(
            sum(dict(result.probabilities).values()),
            1,
        )

    def test_market_contamination(self):
        injected = [
            q("c", "OVER", 20, period="HT"),
            q("c", "UNDER", 1.01, period="HT"),
            q("d", "OVER", 20, line="3.5"),
            q("d", "UNDER", 1.01, line="3.5"),
        ]
        self.assertEqual(
            self.calc(self.good),
            self.calc(self.good + injected),
        )

    def test_missing_and_duplicate_outcomes(self):
        self.assertIsNone(
            self.calc(self.good[:3])
        )
        self.assertIsNone(
            self.calc(
                self.good + [q("b", "OVER", 3.0)]
            )
        )

    def test_future_and_unverified(self):
        future = [
            replace(
                x,
                available_at=NOW + timedelta(seconds=1),
            )
            for x in self.good[2:]
        ]
        self.assertIsNone(
            self.calc(self.good[:2] + future)
        )

        unverified = [
            replace(x, identity_verified=False)
            for x in self.good[2:]
        ]
        self.assertIsNone(
            self.calc(self.good[:2] + unverified)
        )

    def test_stale_and_wrong_match(self):
        stale = [
            replace(
                x,
                available_at=NOW - timedelta(days=4),
            )
            for x in self.good[2:]
        ]
        self.assertIsNone(
            self.calc(self.good[:2] + stale)
        )

        other = [
            replace(x, match_id=99)
            for x in self.good[2:]
        ]
        self.assertIsNone(
            self.calc(self.good[:2] + other)
        )

    def test_latest_snapshot_no_fallback(self):
        latest = q(
            "b",
            "OVER",
            2.4,
            snapshot_id="s2",
            available_at=NOW - timedelta(minutes=1),
        )
        self.assertIsNone(
            self.calc(self.good + [latest])
        )

    def test_aware_clock_required(self):
        with self.assertRaises(ValueError):
            consensus(
                self.good,
                match_id=42,
                market="OU25",
                as_of=datetime(2026, 10, 11),
            )

    def test_other_markets(self):
        for market, line, sides in [
            ("1X2", None, ("H", "D", "A")),
            ("BTTS", None, ("YES", "NO")),
        ]:
            odds = (2.0, 3.0, 4.0)
            rows = [
                q(
                    book,
                    side,
                    price,
                    market=market,
                    line=line,
                )
                for book in ("a", "b")
                for side, price in zip(sides, odds)
            ]

            result = consensus(
                rows,
                match_id=42,
                market=market,
                as_of=NOW,
            )

            self.assertEqual(result.bookmaker_count, 2)
            self.assertAlmostEqual(
                sum(dict(result.probabilities).values()),
                1,
            )
