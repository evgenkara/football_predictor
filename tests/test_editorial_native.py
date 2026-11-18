"""Native content video regression gates: purely synthetic input, no DB/provider calls."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from football.editorial_tournaments import competition_tier, parse_explicit_ids
from football.editorial_video import (
    EditorialMediaError, VideoScene, VideoStory, render_story,
)


class NativeEditorialPolicyTests(unittest.TestCase):
    def test_country_bound_competitions_never_use_substring_matches(self):
        self.assertEqual(competition_tier("Premier League", "England"), "A")
        self.assertEqual(competition_tier("Serie A", "IT"), "A")
        self.assertEqual(competition_tier("Premier League", "UA"), "B")
        self.assertEqual(competition_tier("UEFA Champions League", "World"), "A")
        self.assertIsNone(competition_tier("Premier League", "Indonesia"))
        self.assertIsNone(competition_tier("Liga 3", "ID"))
        self.assertIsNone(competition_tier("Premier League U19", "GB"))
        self.assertIsNone(competition_tier("Champions League", "World"))
        self.assertIsNone(competition_tier("Serie B", "Italy"))

    def test_manual_id_overrides_fail_closed(self):
        self.assertEqual(parse_explicit_ids("A:12,13;B:22;C:34"), {
            12: "A", 13: "A", 22: "B", 34: "C",
        })
        for value in ("A:12;B:12", "A:0", "D:45", "A:1,", "A:1;", "A:-1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_explicit_ids(value)


class NativeVideoTests(unittest.TestCase):
    @staticmethod
    def story():
        return VideoStory(
            platform="youtube",
            slot="morning",
            topic="result",
            match_id=90210,
            tournament_id=1,
            tournament="Demo Premier League",
            home_team="Север",
            away_team="Юг",
            kickoff_utc="2026-11-17T19:00:00+00:00",
            provenance={"match_id": 90210, "synthetic_test_only": True},
            scenes=(
                VideoScene("ИТОГ", "Север — Юг", "Тестовый матч",
                           "Матч завершился. Команды показали характер."),
                VideoScene("СЧЁТ", "2:1", "Победа хозяев",
                           "Финальный счёт — два один."),
                VideoScene("ГОЛЫ", "3", "Всего забито голов",
                           "Команды забили три гола."),
                VideoScene("MAGICSCORE", "Футбол в цифрах",
                           "Magicscore.pro", "Читайте наши разборы на Магикскор."),
            ),
        )

    @unittest.skipUnless(
        all(shutil.which(name) for name in ("ffmpeg", "ffprobe", "espeak-ng")),
        "Missing local ffmpeg/ffprobe/espeak-ng; live CI installs all three",
    )
    def test_real_vertical_mp4_and_idempotent_rerun(self):
        with tempfile.TemporaryDirectory() as root:
            first = render_story(self.story(), output_root=root)
            self.assertEqual(first["publication_eligible"], False)
            self.assertGreater(first["duration_seconds"], 4)
            path = Path(root) / first["path"]
            self.assertTrue(path.is_file())
            self.assertGreater(path.stat().st_size, 10_000)
            self.assertEqual(first["video_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            second = render_story(self.story(), output_root=root)
            self.assertEqual(first, second)
            path.write_bytes(path.read_bytes() + b"tamper")
            with self.assertRaises(EditorialMediaError):
                render_story(self.story(), output_root=root)


if __name__ == "__main__":
    unittest.main()
