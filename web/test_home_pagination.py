"""Pure regression: large fixture days remain complete, nonduplicated, crawlable."""
from unittest.mock import patch

from django.http import Http404
from django.test import SimpleTestCase

from web.views import _paginate_match_groups


class FixturePaginationTests(SimpleTestCase):
    def test_1630_matches_have_exactly_one_position_on_14_pages(self):
        groups = [
            {"id": "priority", "matches": list(range(0, 900))},
            {"id": "regional", "matches": list(range(900, 1630))},
        ]
        with patch("web.views.HOME_MATCHES_PER_PAGE", 120):
            seen = []
            for n in range(1, 15):
                sections, page, pages, total = _paginate_match_groups(
                    groups, str(n)
                )
                self.assertEqual((page, pages, total), (n, 14, 1630))
                values = [
                    item for section in sections for item in section["matches"]
                ]
                self.assertLessEqual(len(values), 120)
                seen.extend(values)
            self.assertEqual(seen, list(range(1630)))
            self.assertEqual(groups[0]["matches"], list(range(900)))

    def test_empty_and_invalid_cases(self):
        with patch("web.views.HOME_MATCHES_PER_PAGE", 120):
            self.assertEqual(
                _paginate_match_groups([], "1"), ([], 1, 1, 0)
            )
            for p in ("nope", "0", "-1", "2", "999999"):
                with self.assertRaises(Http404):
                    _paginate_match_groups([], p)
