from django.core.management.base import BaseCommand

from chronicle.models import CommunityPlatform, Language


PLATFORMS = (
    ("uabets", "UAbets", Language.RU, "uabets_ru"),
    ("reddit_algobetting", "Reddit r/algobetting", Language.EN, "reddit_algobetting_en"),
    ("sportsbookreview", "Sportsbook Review", Language.EN, "sportsbookreview_en"),
    ("indiehackers", "Indie Hackers", Language.EN, "indiehackers_en"),
    ("covers", "Covers", Language.EN, "covers_en"),
    ("reddit_sportsanalytics", "Reddit r/sportsanalytics", Language.EN, "reddit_sportsanalytics_en"),
    ("hackernews_showhn", "Hacker News Show HN", Language.EN, "hackernews_en"),
)


class Command(BaseCommand):
    help = "Create the initial Magicscore community platforms without changing existing records."

    def handle(self, *args, **options):
        created_count = 0
        for slug, name, language, style_profile in PLATFORMS:
            _, created = CommunityPlatform.objects.get_or_create(
                slug=slug,
                defaults={
                    "name": name,
                    "default_language": language,
                    "style_profile": style_profile,
                },
            )
            created_count += created
        self.stdout.write(self.style.SUCCESS(f"Created {created_count} community platforms."))
