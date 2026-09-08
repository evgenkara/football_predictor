"""Offline ML-007C runner: python -m scripts.run_ml007c [--test | CLI options].

Existing registry imports ORM declarations. Initialize only their app with a dummy
backend; do not load project settings, .env or production app startup hooks.
"""
import sys
from contextlib import ExitStack
from unittest.mock import patch


def main():
    with ExitStack() as stack:
        for target in ('socket.create_connection', 'socket.getaddrinfo', 'socket.socket.connect',
                       'socket.socket.connect_ex', 'socket.socket.sendto', 'psycopg.connect',
                       'django.db.backends.base.base.BaseDatabaseWrapper.ensure_connection',
                       'django.db.backends.dummy.base.DatabaseWrapper.ensure_connection',
                       'dotenv.load_dotenv'):
            stack.enter_context(patch(target, side_effect=AssertionError('ML-007C: DB/network/.env forbidden')))
        import django
        from django.conf import settings
        settings.configure(INSTALLED_APPS=['football'], DATABASES={'default': {'ENGINE': 'django.db.backends.dummy'}},
                           USE_TZ=True, SECRET_KEY='offline-unused')
        django.setup()
        if sys.argv[1:] == ['--test']:
            import unittest
            labels = ['tests.safe.' + name for name in (
                'test_multi_market_walk_forward', 'test_multi_market_baselines', 'test_multi_market_target_readiness', 'test_market_score_contract',
                'test_market_target_population', 'test_market_provenance_forensics', 'test_market_kickoff_quarantine')]
            result = unittest.TextTestRunner(verbosity=1).run(unittest.defaultTestLoader.loadTestsFromNames(labels))
            return not result.wasSuccessful()
        from predictions.services.multi_market_walk_forward import main as experiment
        experiment()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
