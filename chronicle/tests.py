from io import StringIO

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from chronicle.models import ChronicleEntry, CommunityDraft, CommunityPlatform, CommunityThread, Language
from chronicle.services.community_context import build_community_context


class ChronicleFoundationTests(TestCase):
    def setUp(self):
        self.entry = ChronicleEntry.objects.create(
            event_key="predictions_settled_100",
            occurred_at=timezone.now(),
            category=ChronicleEntry.Category.EXPERIMENT,
            title="Magicscore Express Shadow reached 100 settled predictions",
            facts={"experiment": "MSX060", "settled": 100, "wins": 43, "losses": 57},
            metrics={"roi": 6.4, "average_odds": 3.12},
        )
        self.platform = CommunityPlatform.objects.create(
            name="Example", slug="example", default_language=Language.EN,
            style_profile="technical_en",
        )
        self.thread = CommunityThread.objects.create(
            platform=self.platform, name="Progress log", acquisition_code="EXAMPLE"
        )

    def test_entry_stores_canonical_data(self):
        entry = ChronicleEntry.objects.get(pk=self.entry.pk)
        self.assertEqual(entry.facts["settled"], 100)
        self.assertEqual(entry.facts["experiment"], "MSX060")
        self.assertEqual(entry.metrics, {"roi": 6.4, "average_odds": 3.12})

    def test_platform_language_is_thread_default(self):
        self.assertEqual(self.platform.default_language, Language.EN)
        self.assertEqual(self.thread.effective_language, Language.EN)

    def test_thread_language_override(self):
        self.thread.language = Language.RU
        self.assertEqual(self.thread.effective_language, Language.RU)

    def test_style_profile_inheritance_and_override(self):
        self.assertEqual(self.thread.effective_style_profile, "technical_en")
        self.thread.style_profile = "forum_ru"
        self.assertEqual(self.thread.effective_style_profile, "forum_ru")

    def test_duplicate_draft_is_prevented(self):
        fields = {
            "chronicle_entry": self.entry,
            "thread": self.thread,
            "language": Language.EN,
            "style_profile": "technical_en",
            "body": "A native community update",
        }
        CommunityDraft.objects.create(**fields)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CommunityDraft.objects.create(**fields)
        self.assertEqual(CommunityDraft.objects.count(), 1)

    def test_context_uses_target_thread_and_canonical_facts(self):
        self.thread.language = Language.RU
        self.thread.style_profile = "forum_ru"
        context = build_community_context(self.entry, self.thread)
        self.assertEqual(context["canonical_event"]["event_key"], self.entry.event_key)
        self.assertEqual(context["effective_language"], Language.RU)
        self.assertEqual(context["effective_style_profile"], "forum_ru")
        self.assertEqual(context["platform"]["slug"], "example")
        self.assertEqual(context["acquisition_code"], "EXAMPLE")
        self.assertEqual(context["facts"], self.entry.facts)
        self.assertEqual(context["metrics"], self.entry.metrics)

    def test_seed_creates_seven_platforms_and_is_idempotent(self):
        expected = {
            "uabets": (Language.RU, "uabets_ru"),
            "reddit_algobetting": (Language.EN, "reddit_algobetting_en"),
            "sportsbookreview": (Language.EN, "sportsbookreview_en"),
            "indiehackers": (Language.EN, "indiehackers_en"),
            "covers": (Language.EN, "covers_en"),
            "reddit_sportsanalytics": (Language.EN, "reddit_sportsanalytics_en"),
            "hackernews_showhn": (Language.EN, "hackernews_en"),
        }
        call_command("seed_magicscore_community", stdout=StringIO())
        self.assertEqual(CommunityPlatform.objects.count(), 8)
        for slug, (language, profile) in expected.items():
            platform = CommunityPlatform.objects.get(slug=slug)
            self.assertEqual((platform.default_language, platform.style_profile), (language, profile))
        platform = CommunityPlatform.objects.get(slug="uabets")
        platform.notes = "Custom moderation notes"
        platform.save()
        call_command("seed_magicscore_community", stdout=StringIO())
        self.assertEqual(CommunityPlatform.objects.count(), 8)
        platform.refresh_from_db()
        self.assertEqual(platform.notes, "Custom moderation notes")
