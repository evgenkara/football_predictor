"""Content editorial whitelist and reused premium motion engine regression gates."""

import hashlib
from pathlib import Path
import shutil
import tempfile
import unittest

from football.editorial_tournaments import competition_tier, parse_explicit_ids
from football.editorial_video import VideoScene, VideoStory
from football.editorial_premium import premium_timeline, PROFILES
from content_engine.presentation import get_presentation_profile
from content_engine.rendering.frames import FrameRenderer
from content_engine.rendering.motion import motion_state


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


class PremiumMotionTests(unittest.TestCase):
    @staticmethod
    def story(topic="result"):
        return VideoStory(
            platform="youtube", slot="morning", topic=topic,
            match_id=90210, tournament_id=1,
            tournament="Демонстрационная лига",
            home_team="Север", away_team="Юг",
            kickoff_utc="2026-11-17T19:00:00+00:00",
            provenance={
                "result": {"home": 2, "away": 1},
                "synthetic_demo": True,
            },
            scenes=(
                VideoScene("ПОСЛЕ МАТЧА", "Север — Юг", "Вымышленные команды",
                           "Север встречался с Югом в демонстрационном матче."),
                VideoScene("РЕЗУЛЬТАТ", "2:1", "Победа хозяев",
                           "В демо хозяева победили со счётом два один."),
                VideoScene("ГОЛЫ", "3", "Всего забито",
                           "В демонстрации было три гола."),
                VideoScene("MAGICSCORE", "Футбол в цифрах",
                           "Magicscore.pro", "Все подробности на Магикскор."),
            ),
        )

    def test_27_second_motion_profile_is_used(self):
        plan = premium_timeline(self.story())
        self.assertEqual(plan.duration_ms, 27_000)
        self.assertEqual(len(plan.scenes), 5)
        self.assertEqual(get_presentation_profile(PROFILES["result"]).motion.key, "scoreboard_snap")

    def test_original_motion_renderer_frames_are_visually_distinct(self):
        scene = premium_timeline(self.story()).scenes[2]
        profile = get_presentation_profile(PROFILES["result"])
        with tempfile.TemporaryDirectory() as d:
            renderer = FrameRenderer(presentation_profile=profile)
            first, second = Path(d) / "a.png", Path(d) / "b.png"
            renderer.render(scene, motion_state(scene, 100, motion_profile=profile.motion), first)
            renderer.render(scene, motion_state(scene, 1600, motion_profile=profile.motion), second)
            self.assertNotEqual(hashlib.sha256(first.read_bytes()).hexdigest(),
                                hashlib.sha256(second.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
