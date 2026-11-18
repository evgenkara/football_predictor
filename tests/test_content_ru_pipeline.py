"""Offline Russian editorial unit tests. No DB connections or provider HTTP."""

import hashlib
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "editorial-test-only-secret")
os.environ.setdefault("DB_NAME", "unused_editorial")
os.environ.setdefault("DB_USER", "unused_editorial")
os.environ.setdefault("DB_PASSWORD", "unused_editorial")
os.environ.setdefault("MAGICSCORE_CONTENT_ENGINE_ENABLED", "1")

import django
django.setup()

from content_engine.audio.ru_narration import russian_narration_plan, _spoken_percent
from content_engine.generation.models import GeneratedPredictionSignal
from content_engine.generation.ru_templates import localized_signal, prediction_of_day_ru
from content_engine.management.commands.produce_editorial_videos import choose_distinct_opportunities
from content_engine.opportunities.models import OpportunityContentType
from content_engine.rendering.models import RenderContent, RenderMatch, RenderSignal
from content_engine.rendering.scenes import build_prediction_of_day_timeline
from content_engine.services.media_readiness import is_editorial_video_publishable


class RussianEditorialTests(unittest.TestCase):
    def setUp(self):
        self.match = SimpleNamespace(
            start_timestamp=datetime(2026, 11, 20, 17, 30, tzinfo=timezone.utc),
            home_team=SimpleNamespace(name="Арсенал"),
            away_team=SimpleNamespace(name="Ливерпуль"),
            tournament=SimpleNamespace(name="Premier League"),
        )

    def test_signal_is_translated_without_ever_changing_source_probability(self):
        signal = GeneratedPredictionSignal(
            market="both_teams_to_score", label="Both teams to score — Yes",
            probability=0.67, separation=0.34, selection="yes",
        )
        ru = localized_signal(signal, self.match)
        self.assertEqual(ru.label, "Обе забьют: да")
        self.assertEqual((ru.market, ru.selection, ru.probability, ru.separation),
                         (signal.market, signal.selection, signal.probability, signal.separation))
        title, hook, sections, cta = prediction_of_day_ru(self.match, (ru,))
        self.assertIn("Арсенал", title)
        self.assertIn("67%", " ".join(section.text for section in sections))
        self.assertIn("Magicscore.pro", cta.text)
        self.assertIn("Киеву", " ".join(section.text for section in sections))

    def test_russian_timed_cues_and_percent_morphology(self):
        content = RenderContent(
            content_type="prediction_of_day",
            title="Прогноз", hook="Разбор",
            script_text="Разбор по фактам.",
            match=RenderMatch(
                "Арсенал", "Ливерпуль", "Premier League",
                "2026-11-20T17:30:00Z",
            ),
            context="Турнир и время.", cta="Подробности на Magicscore.pro.",
            signals=(RenderSignal("Обе забьют: да", 0.61),),
            language="ru",
        )
        timeline = build_prediction_of_day_timeline(content)
        item = SimpleNamespace(language="ru", content_type="prediction_of_day")
        plan = russian_narration_plan(
            item, content, timeline, presentation_timezone="Europe/Kyiv"
        )
        self.assertEqual(plan.language, "ru")
        self.assertGreaterEqual(len(plan.cues), 3)
        self.assertTrue(any("%" in cue.caption_text for cue in plan.cues))
        self.assertTrue(all(" percent" not in cue.text for cue in plan.cues))
        self.assertEqual(_spoken_percent(61 / 100), "61 процент")
        self.assertEqual(_spoken_percent(62 / 100), "62 процента")
        self.assertEqual(_spoken_percent(75 / 100), "75 процентов")
        self.assertEqual(_spoken_percent(11 / 100), "11 процентов")

    def test_distinct_selection_is_bounded(self):
        candidates = [
            SimpleNamespace(content_type=kind, match_id=match)
            for kind in (
                OpportunityContentType.POST_MATCH_REVIEW,
                OpportunityContentType.MATCH_PREVIEW,
                OpportunityContentType.PREDICTION_OF_DAY,
            )
            for match in range(1, 15)
        ]
        picked = choose_distinct_opportunities(candidates, 9)
        self.assertEqual(len(picked), 9)
        self.assertEqual(len({p.match_id for p in picked}), 9)

    def test_diagnostic_audio_cannot_enter_planner(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            video = root / "artifacts/content/renders/2026/11/clip.mp4"
            video.parent.mkdir(parents=True)
            video.write_bytes(b"test video payload")
            sha = hashlib.sha256(video.read_bytes()).hexdigest()
            render = SimpleNamespace(
                artifact_path="artifacts/content/renders/2026/11/clip.mp4",
                artifact_sha256=sha, render_key="test-render",
            )
            item = SimpleNamespace(pk=77, language="ru")
            manifest = root / "artifacts/content/manifests/2026/11/clip.json"
            manifest.parent.mkdir(parents=True)
            data = {
                "production_eligible": False,
                "voice_is_fake": False,
                "voice_backend_class": "local_diagnostic",
                "content_item_id": 77, "language": "ru",
                "final_render_key": "test-render",
                "final_video_sha256": sha,
                "music_asset": {"usage_approved": True},
            }
            manifest.write_text(json.dumps(data), encoding="utf-8")
            self.assertFalse(is_editorial_video_publishable(item, render, artifact_root=root))
            data.update(production_eligible=True, voice_backend_class="neural_chatterbox")
            manifest.write_text(json.dumps(data), encoding="utf-8")
            self.assertTrue(is_editorial_video_publishable(item, render, artifact_root=root))
            video.write_bytes(b"tampered")
            self.assertFalse(is_editorial_video_publishable(item, render, artifact_root=root))


if __name__ == "__main__":
    unittest.main()
