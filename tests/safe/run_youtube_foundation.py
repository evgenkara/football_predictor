"""Run YT foundation, adapter acceptance and generic contracts with IO blocked before setup.

Usage: .venv/bin/python -m tests.safe.run_youtube_foundation
"""
import os
from contextlib import ExitStack
from unittest.mock import patch


def main():
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings_test"
    with ExitStack() as stack:
        # settings_test imports settings, which otherwise reads the local .env.
        stack.enter_context(patch("dotenv.load_dotenv", return_value=False))
        guards = [stack.enter_context(patch(target, side_effect=AssertionError("Network/DB forbidden")))
                  for target in (
                      "socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                      "socket.socket.connect_ex", "socket.socket.sendto",
                      "django.db.backends.base.base.BaseDatabaseWrapper.ensure_connection",
                  )]
        import django
        django.setup()
        from django.test.runner import DiscoverRunner
        failures = DiscoverRunner(verbosity=2).run_tests([
            "tests.safe.test_youtube_foundation",
            "tests.safe.test_youtube_oauth",
            "tests.safe.test_youtube_adapter",
            "tests.safe.test_youtube_boundary",
            "tests.safe.test_platform_adapters.AdapterRegistryTests",
            "tests.safe.test_platform_adapters.AdapterErrorContractTests",
        ])
        for guard in guards:
            guard.assert_not_called()
        return bool(failures)


if __name__ == "__main__":
    raise SystemExit(main())
