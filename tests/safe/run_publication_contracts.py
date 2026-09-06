"""YT-001B1 regressions: dotenv/network/PostgreSQL blocked before Django setup."""
import os
import sys
from contextlib import ExitStack
from unittest.mock import patch


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    with ExitStack() as stack:
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        guards = [stack.enter_context(patch(target, side_effect=AssertionError("Network/PostgreSQL forbidden")))
                  for target in ("socket.create_connection", "socket.getaddrinfo",
                                 "socket.socket.connect", "socket.socket.connect_ex",
                                 "socket.socket.sendto", "psycopg.connect")]
        import django
        django.setup()
        from django.conf import settings
        assert settings.DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3"
        assert settings.DATABASES["default"]["NAME"] == ":memory:"
        from django.core.management import call_command
        from django.test.runner import DiscoverRunner
        if sys.argv[1:] == ["--migration-check"]:
            call_command("makemigrations", "content_engine", check=True, dry_run=True)
            call_command("check")
            failures = 0
        else:
            labels = sys.argv[1:] or ["tests.safe." + name for name in (
                "test_publication_metadata", "test_youtube_boundary", "test_youtube_foundation",
                "test_youtube_adapter", "test_content_publications", "test_content_review",
                "test_daily_content_planner",
                "test_publication_worker", "test_platform_adapters", "test_instagram_foundation",
                "test_instagram_live", "test_facebook_foundation", "test_facebook_adapter",
                "test_delivery_runtime", "test_deliver_publication_job",
            )]
            failures = DiscoverRunner(verbosity=1).run_tests(labels)
        for guard in guards:
            guard.assert_not_called()
        return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
