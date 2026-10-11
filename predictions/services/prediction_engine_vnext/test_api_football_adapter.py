import unittest

from datetime import datetime, timedelta, timezone

from .api_football_adapter import adapt_api_football_odds
from .market import consensus


NOW = datetime(2026, 10, 11, 10, tzinfo=timezone.utc)


def bet(mid, name, values):
    return {
        "id": mid,
        "name": name,
        "values": [
            {"value": side, "odd": str(odd)}
            for side, odd in values
        ],
    }


def sample():
    books = []

    for book_id in (10, 20):
        books.append({
            "id": book_id,
            "bets": [
                bet(1, "Match Winner", [
                    ("Home", 2.1),
                    ("Draw", 3.2),
                    ("Away", 3.6),
                ]),
                bet(5, "Goals Over/Under", [
                    ("Over 2.5", 1.9),
                    ("Under 2.5", 1.9),
                ]),
                bet(8, "Both Teams Score", [
                    ("Yes", 1.8),
                    ("No", 2.0),
                ]),
            ],
        })

    return {
        "response": [{
            "fixture": {"id": 98765},
            "bookmakers": books,
        }],
    }


def parse(raw):
    return adapt_api_football_odds(
        raw,
        match_id=42,
        provider_fixture_id=98765,
        snapshot_id=100,
        available_at=NOW - timedelta(minutes=10),
    )


class AdapterTest(unittest.TestCase):

    def test_three_markets(self):
        quotes = parse(sample())
        self.assertEqual(len(quotes), 14)

        for market in ("1X2", "OU25", "BTTS"):
            result = consensus(
                quotes,
                match_id=42,
                market=market,
                as_of=NOW,
            )

            self.assertIsNotNone(result)
            self.assertEqual(result.bookmaker_count, 2)

            self.assertAlmostEqual(
                sum(dict(result.probabilities).values()),
                1.0,
            )

    def test_wrong_fixture_rejected(self):
        raw = sample()
        raw["response"][0]["fixture"]["id"] = 99999

        self.assertEqual(parse(raw), [])

    def test_market_id_contamination_rejected(self):
        raw = sample()

        raw["response"][0]["bookmakers"][0]["bets"].extend([
            bet(99, "Goals Over/Under", [
                ("Over 2.5", 20),
                ("Under 2.5", 1.01),
            ]),
            bet(5, "First Half Goals", [
                ("Over 2.5", 20),
                ("Under 2.5", 1.01),
            ]),
            bet(8, "First Half Both Teams Score", [
                ("Yes", 20),
                ("No", 1.01),
            ]),
        ])

        self.assertEqual(
            parse(raw),
            parse(sample()),
        )

    def test_wrong_line_rejected(self):
        raw = sample()

        raw["response"][0]["bookmakers"][0]["bets"].append(
            bet(5, "Goals Over/Under", [
                ("Over 3.5", 2.5),
                ("Under 3.5", 1.5),
            ])
        )

        self.assertEqual(
            parse(raw),
            parse(sample()),
        )

    def test_partial_book_rejected_by_consensus(self):
        raw = sample()

        raw["response"][0]["bookmakers"][1]["bets"][1]["values"] = [
            {"value": "Over 2.5", "odd": "1.9"}
        ]

        result = consensus(
            parse(raw),
            match_id=42,
            market="OU25",
            as_of=NOW,
        )

        self.assertIsNone(result)

    def test_multiple_fixture_blocks_rejected(self):
        raw = sample()
        raw["response"].append(raw["response"][0].copy())

        self.assertEqual(parse(raw), [])

    def test_invalid_odds_rejected(self):
        raw = sample()

        raw["response"][0]["bookmakers"][0]["bets"][1]["values"][0]["odd"] = "nan"

        result = consensus(
            parse(raw),
            match_id=42,
            market="OU25",
            as_of=NOW,
        )

        self.assertIsNone(result)

    def test_future_quotes_rejected(self):
        quotes = adapt_api_football_odds(
            sample(),
            match_id=42,
            provider_fixture_id=98765,
            snapshot_id=100,
            available_at=NOW + timedelta(minutes=1),
        )

        self.assertIsNone(
            consensus(
                quotes,
                match_id=42,
                market="OU25",
                as_of=NOW,
            )
        )
