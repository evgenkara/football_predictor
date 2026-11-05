"""Regression tests: cache only primitive shared day rows, never LIVE or user state."""
from datetime import timedelta
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from web.services.home_index_cache import INDEX_FIELDS, fixture_day_index_rows


class FixtureDayIndexCacheTests(SimpleTestCase):
    def setUp(self):
        self.now = timezone.now()
        self.start = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
        self.end = self.start + timedelta(days=1)
        self.rows = [(123, 20, 3, 4, self.now, "scheduled", None, None)]
        self.queryset = Mock()
        self.queryset.order_by.return_value.values_list.return_value = self.rows

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=False)
    def test_safe_default_skips_cache(self):
        with patch("web.services.home_index_cache.cache") as cache:
            self.assertEqual(fixture_day_index_rows(
                self.queryset, start=self.start, end=self.end
            ), self.rows)
            cache.get.assert_not_called()
            cache.set.assert_not_called()

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=True)
    def test_cache_hit_does_not_read_database(self):
        with patch("web.services.home_index_cache.cache") as cache:
            cache.get.return_value = self.rows
            self.assertEqual(fixture_day_index_rows(
                self.queryset, start=self.start, end=self.end
            ), self.rows)
            self.queryset.order_by.assert_not_called()
            cache.set.assert_not_called()

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=True)
    def test_cache_miss_caches_only_columns_with_live_ttl(self):
        with patch("web.services.home_index_cache.cache") as cache:
            cache.get.return_value = None
            self.assertEqual(fixture_day_index_rows(
                self.queryset, start=self.start, end=self.end
            ), self.rows)
            self.queryset.order_by.assert_called_once_with(
                "start_timestamp", "tournament__name"
            )
            self.queryset.order_by.return_value.values_list.assert_called_once_with(
                *INDEX_FIELDS
            )
            self.assertEqual(cache.set.call_args.kwargs["timeout"], 5)
            self.assertEqual(cache.set.call_args.args[1], self.rows)

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=True)
    def test_live_route_is_not_cached(self):
        with patch("web.services.home_index_cache.cache") as cache:
            fixture_day_index_rows(self.queryset, start=self.start,
                                   end=self.end, live_only=True)
            cache.get.assert_not_called()
            cache.set.assert_not_called()

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=True)
    def test_cache_errors_fail_open_to_database(self):
        with patch("web.services.home_index_cache.cache") as cache:
            cache.get.side_effect = RuntimeError("redis disconnected")
            self.assertEqual(fixture_day_index_rows(
                self.queryset, start=self.start, end=self.end
            ), self.rows)

    @override_settings(MAGICSCORE_HOME_INDEX_CACHE_ENABLED=True)
    def test_old_history_has_bounded_ttl(self):
        old_start = self.start - timedelta(days=100)
        with patch("web.services.home_index_cache.cache") as cache:
            cache.get.return_value = None
            fixture_day_index_rows(
                self.queryset, start=old_start,
                end=old_start + timedelta(days=1)
            )
            self.assertEqual(cache.set.call_args.kwargs["timeout"], 120)
