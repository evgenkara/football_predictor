from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from chronicle.models import ChronicleEntry, CommunityDraft, CommunityPlatform, CommunityThread, Language
from chronicle.services.draft_generator import generate_community_draft, generate_pending_community_drafts


class DraftGeneratorTests(TestCase):
    def setUp(self):
        self.entry = ChronicleEntry.objects.create(
            event_key="prediction_settled_1000", occurred_at=timezone.now(),
            category=ChronicleEntry.Category.PREDICTIONS,
            title="Magicscore reached 1000 settled prospective predictions",
            visibility=ChronicleEntry.Visibility.PUBLIC,
            facts={"settled_threshold": 1000, "actual_settled_at_collection": 2115,
                   "crossing_time_known": True},
            metrics={"wins": 1823, "losses": 292, "accuracy": 86.2,
                     "scope": "current_prospective_snapshot"})
        self.ru_platform = CommunityPlatform.objects.create(
            name="UAbets", slug="uabets", default_language=Language.RU,
            style_profile="uabets_ru", link_policy=CommunityPlatform.LinkPolicy.ALLOWED)
        self.en_platform = CommunityPlatform.objects.create(
            name="Reddit r/algobetting", slug="reddit_algobetting",
            default_language=Language.EN, style_profile="reddit_algobetting_en",
            link_policy=CommunityPlatform.LinkPolicy.RESTRICTED)
        self.ru_thread = CommunityThread.objects.create(
            platform=self.ru_platform, name="Builder log", status=CommunityThread.Status.ACTIVE,
            acquisition_code="UA", links_allowed=True)
        self.en_thread = CommunityThread.objects.create(
            platform=self.en_platform, name="Model updates", status=CommunityThread.Status.ACTIVE,
            acquisition_code="REDDIT", links_allowed=True)

    def test_native_ru_and_en_drafts_from_same_entry(self):
        ru = generate_community_draft(self.entry, self.ru_thread).draft
        en = generate_community_draft(self.entry, self.en_thread).draft
        self.assertEqual((ru.language, en.language), (Language.RU, Language.EN))
        self.assertIn("Небольшое обновление", ru.body)
        self.assertIn("Forward-testing update", en.body)
        self.assertIn("мой проект", ru.body)
        self.assertIn("calibration", en.body)
        self.assertNotEqual(ru.body, en.body)
        self.assertIn("1 000", ru.body)
        self.assertIn("2,115", en.body)
        self.assertIn("текущего среза", ru.body)
        self.assertIn("86,2%", ru.body)
        self.assertIn("Current collection snapshot (2,115 settled), not the threshold crossing", en.body)
        self.assertNotIn("when Magicscore reached 1,000", en.body)
        self.assertEqual(ru.generator_metadata["generator"], "template_v1")
        self.assertEqual(ru.generator_metadata["entry_event_key"], self.entry.event_key)
        self.assertEqual(ru.generator_metadata["style_profile"], "uabets_ru")
        self.assertEqual(ru.generator_metadata["language"], Language.RU)
        self.assertTrue(ru.generator_metadata["generated_from_metrics_snapshot"])
        self.assertEqual(ru.generator_metadata["acquisition"]["code"], "UA")
        self.assertIsNone(en.generator_metadata["acquisition"])
        self.assertNotIn("http", en.body)
        self.assertNotIn("{magicscore_acquisition_url}", en.body)

    def test_thread_language_and_style_override(self):
        self.en_thread.language = Language.RU
        self.en_thread.style_profile = "indiehackers_en"
        self.en_thread.save()
        draft = generate_community_draft(self.entry, self.en_thread).draft
        self.assertEqual(draft.language, Language.RU)
        self.assertEqual(draft.style_profile, "indiehackers_en")
        self.assertIn("Разрабатываю Magicscore", draft.body)
        self.assertNotIn("Forward-testing update", draft.body)

    def test_ineligible_entry_and_thread(self):
        self.entry.visibility = ChronicleEntry.Visibility.INTERNAL
        self.entry.save()
        self.assertEqual(generate_community_draft(self.entry, self.ru_thread).action, "skipped")
        self.entry.visibility = ChronicleEntry.Visibility.PUBLIC
        self.ru_thread.status = CommunityThread.Status.PAUSED
        self.ru_thread.save()
        self.assertEqual(generate_community_draft(self.entry, self.ru_thread).action, "skipped")
        self.assertEqual(CommunityDraft.objects.count(), 0)

    def test_repeated_generation_and_human_statuses(self):
        first = generate_community_draft(self.entry, self.ru_thread)
        original = first.draft.body
        self.assertEqual(generate_community_draft(self.entry, self.ru_thread).action, "existing")
        self.assertEqual(CommunityDraft.objects.count(), 1)
        for status in (CommunityDraft.Status.REVIEWED, CommunityDraft.Status.PUBLISHED):
            first.draft.status = status
            first.draft.body = "Human edited"
            first.draft.save()
            outcome = generate_community_draft(self.entry, self.ru_thread, force=True)
            self.assertEqual(outcome.action, "skipped")
            first.draft.refresh_from_db()
            self.assertEqual(first.draft.body, "Human edited")
        self.assertNotEqual(original, "Human edited")

    def test_skipped_requires_force_and_force_resets_to_draft(self):
        draft = generate_community_draft(self.entry, self.ru_thread).draft
        draft.status = CommunityDraft.Status.SKIPPED
        draft.body = "Intentionally skipped"
        draft.save()
        self.assertEqual(generate_community_draft(self.entry, self.ru_thread).action, "existing")
        self.assertEqual(generate_community_draft(self.entry, self.ru_thread, force=True).action, "updated")
        draft.refresh_from_db()
        self.assertEqual(draft.status, CommunityDraft.Status.DRAFT)
        self.assertNotEqual(draft.body, "Intentionally skipped")

    def test_dry_run_has_zero_writes_and_reports_targets(self):
        output = StringIO()
        call_command("generate_magicscore_community_drafts", "--dry-run", stdout=output)
        self.assertEqual(CommunityDraft.objects.count(), 0)
        self.assertIn("eligible entries: 1", output.getvalue())
        self.assertIn("active threads: 2", output.getvalue())
        self.assertIn("would_create: 2", output.getvalue())
        result = generate_pending_community_drafts(event_key=self.entry.event_key,
                                                   platform="uabets", dry_run=True)
        self.assertEqual(result.totals["would_create"], 1)
        self.assertEqual(CommunityDraft.objects.count(), 0)

    def test_missing_metrics_produces_clean_text(self):
        self.entry.metrics = {}
        self.entry.facts = {"settled_threshold": 1000}
        self.entry.save()
        for thread in (self.ru_thread, self.en_thread):
            draft = generate_community_draft(self.entry, thread).draft
            self.assertNotIn("N/A", draft.body)
            self.assertNotIn("None", draft.body)
            self.assertNotIn("ROI:", draft.body)
            self.assertNotIn("\n\n\n", draft.body)

    def test_only_settled_count_is_still_a_clean_update(self):
        self.entry.facts = {"settled": 37}
        self.entry.metrics = {}
        self.entry.save()
        draft = generate_community_draft(self.entry, self.en_thread).draft
        self.assertIn("Settled sample: 37.", draft.body)
        self.assertNotIn("accuracy", draft.body.lower())
        self.assertNotIn("ROI", draft.body)

    def test_russian_manual_event_avoids_english_canonical_title(self):
        self.entry.category = ChronicleEntry.Category.DATA
        self.entry.title = "New dataset ingestion pipeline"
        self.entry.facts = {}
        self.entry.metrics = {}
        self.entry.save()
        draft = generate_community_draft(self.entry, self.ru_thread).draft
        self.assertIn("Обновление Magicscore: данные.", draft.body)
        self.assertNotIn("New dataset ingestion pipeline", draft.body)

    def test_all_profiles_and_category_families_render(self):
        profiles = ("uabets_ru", "reddit_algobetting_en", "sportsbookreview_en",
                    "indiehackers_en", "covers_en", "reddit_sportsanalytics_en", "hackernews_en")
        categories = ("PREDICTIONS", "MILESTONE", "MODEL", "RELEASE", "EXPERIMENT",
                      "PRODUCT", "TELEGRAM", "DATA", "API", "ANDROID", "SYSTEM")
        for profile in profiles:
            self.en_thread.style_profile = profile
            for category in categories:
                self.entry.category = category
                draft = generate_community_draft(self.entry, self.en_thread, dry_run=True).draft
                self.assertTrue(draft.body.strip(), (profile, category))
                self.assertNotIn("N/A", draft.body)

    def test_sportsanalytics_does_not_lead_with_gambling_or_roi(self):
        self.en_thread.style_profile = "reddit_sportsanalytics_en"
        self.en_thread.save()
        self.entry.metrics["roi"] = 12.3
        draft = generate_community_draft(self.entry, self.en_thread).draft
        self.assertIn("football forecasting", draft.body)
        self.assertNotIn("ROI", draft.body)
        self.assertNotIn("betting", draft.body.lower())
