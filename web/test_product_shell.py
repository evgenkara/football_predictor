from html.parser import HTMLParser
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from football.models import Match, Season, Team, Tournament
from web.services.team_center import team_slug, team_url


class _ShellParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.main_count = 0
        self.h1_count = 0
        self.hrefs = []
        self.ids = set()
        self.nav_stack = []
        self.active_nav_items = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        classes = set(attributes.get("class", "").split())

        if tag == "main":
            self.main_count += 1
        elif tag == "h1":
            self.h1_count += 1

        element_id = attributes.get("id")
        if element_id:
            self.ids.add(element_id)

        if tag == "a":
            href = attributes.get("href")
            if href is not None:
                self.hrefs.append(href)

            if self.nav_stack and "active" in classes:
                self.active_nav_items.append(
                    (
                        self.nav_stack[-1],
                        attributes.get("data-nav-item"),
                    )
                )

        if tag == "nav":
            if "desktop-nav" in classes:
                self.nav_stack.append("desktop")
            elif "mobile-nav" in classes:
                self.nav_stack.append("mobile")
            else:
                self.nav_stack.append(None)

    def handle_endtag(self, tag):
        if tag == "nav" and self.nav_stack:
            self.nav_stack.pop()


def _parse(response):
    parser = _ShellParser()
    parser.feed(response.content.decode())
    return parser


class TeamCanonicalUrlRegressionTests(TestCase):
    def test_team_slug_prefers_stored_slug_over_name(self):
        liverpool = Team.objects.create(
            name="Liverpool FC",
            slug="liverpool",
        )
        roma = Team.objects.create(
            name="AS Roma",
            slug="roma",
        )

        self.assertEqual(team_slug(liverpool), "liverpool")
        self.assertEqual(team_slug(roma), "roma")

    def test_team_slug_keeps_normal_stored_slug(self):
        team = Team.objects.create(
            name="Magic United",
            slug="magic-united",
        )

        self.assertEqual(team_slug(team), "magic-united")

    def test_team_slug_falls_back_only_when_missing(self):
        team = Team.objects.create(
            name="Fallback City FC",
            slug="",
        )

        self.assertEqual(team_slug(team), "fallback-city-fc")

    def test_wrong_slug_redirects_permanently_to_canonical_url(self):
        team = Team.objects.create(
            name="Liverpool FC",
            slug="liverpool",
        )

        response = self.client.get(
            reverse(
                "web:team-detail",
                kwargs={"team_id": team.pk, "slug": "liverpool-fc"},
            )
        )

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response.url, team_url(team))

    def test_final_team_page_has_self_canonical(self):
        team = Team.objects.create(
            name="AS Roma",
            slug="roma",
        )

        response = self.client.get(team_url(team))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'<link rel="canonical" href="https://magicscore.pro{team_url(team)}">',
            html=True,
        )
        self.assertContains(
            response,
            f'"item":"https://magicscore.pro{team_url(team)}"',
        )

    def test_team_sitemap_uses_final_canonical_url_without_redirect(self):
        team = Team.objects.create(
            name="Liverpool FC",
            slug="liverpool",
        )

        sitemap = self.client.get(
            reverse("web:sitemap-teams", kwargs={"page": 1})
        )

        self.assertContains(
            sitemap,
            f"<loc>https://magicscore.pro{team_url(team)}</loc>",
            html=False,
        )
        final = self.client.get(team_url(team), follow=False)
        self.assertEqual(final.status_code, 200)


class ProductShellRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.home_team = Team.objects.create(
            name="Shell Home",
            slug="shell-home",
        )
        cls.away_team = Team.objects.create(
            name="Shell Away",
            slug="shell-away",
        )
        tournament = Tournament.objects.create(name="Shell League")
        season = Season.objects.create(
            tournament=tournament,
            name="2026",
        )
        cls.match = Match.objects.create(
            home_team=cls.home_team,
            away_team=cls.away_team,
            tournament=tournament,
            season=season,
            start_timestamp=timezone.now(),
            status="scheduled",
        )

    def test_public_pages_have_one_main_and_one_page_h1(self):
        urls = (
            reverse("web:home"),
            reverse("web:match-detail", args=[self.match.pk]),
            team_url(self.home_team),
            reverse("web:account-login"),
            reverse("web:account-register"),
            reverse("web:policy"),
            reverse("web:privacy-policy"),
            reverse("web:cookie-policy"),
            reverse("web:terms"),
        )

        for url in urls:
            with self.subTest(url=url):
                response = self.client.get(url)
                parser = _parse(response)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(parser.main_count, 1)
                self.assertEqual(parser.h1_count, 1)

    def test_skip_link_targets_main_content(self):
        response = self.client.get(reverse("web:home"))
        parser = _parse(response)

        self.assertIn("#main-content", parser.hrefs)
        self.assertIn("main-content", parser.ids)

    def test_navigation_and_footer_have_no_dead_links(self):
        response = self.client.get(reverse("web:home"))
        parser = _parse(response)

        self.assertNotIn("#", parser.hrefs)
        self.assertFalse(
            any(
                href.lower().startswith("javascript:void(0)")
                for href in parser.hrefs
            )
        )

        home_fragments = {
            href.split("#", 1)[1]
            for href in parser.hrefs
            if href.startswith("/#")
        }
        self.assertTrue(home_fragments.issubset(parser.ids))

    def test_matches_is_active_only_on_home_and_match(self):
        cases = (
            (reverse("web:home"), [("desktop", "matches"), ("mobile", "matches")]),
            (
                reverse("web:match-detail", args=[self.match.pk]),
                [("desktop", "matches"), ("mobile", "matches")],
            ),
            (team_url(self.home_team), []),
            (reverse("web:privacy-policy"), []),
        )

        for url, expected in cases:
            with self.subTest(url=url):
                parser = _parse(self.client.get(url))
                self.assertEqual(parser.active_nav_items, expected)

    def test_profile_is_active_for_account_auth_pages_only(self):
        user = get_user_model().objects.create_user(
            username="shell-user",
            password="shell-password-123",
        )

        for route_name in ("account-login", "account-register"):
            with self.subTest(route_name=route_name):
                parser = _parse(self.client.get(reverse(f"web:{route_name}")))
                self.assertEqual(parser.active_nav_items, [("mobile", "profile")])

        self.client.force_login(user)
        parser = _parse(self.client.get(reverse("web:account")))
        self.assertEqual(parser.active_nav_items, [("mobile", "profile")])

    def test_search_overlay_has_modal_dialog_semantics(self):
        response = self.client.get(reverse("web:home"))

        self.assertContains(response, 'role="dialog"')
        self.assertContains(response, 'aria-modal="true"')
        self.assertContains(response, 'aria-labelledby="global-search-title"')
        self.assertContains(response, 'aria-controls="global-search-dialog"')

    def test_search_script_manages_modal_focus(self):
        script = Path("web/static/web/global-search.js").read_text()

        self.assertIn("input.focus()", script)
        self.assertIn("previouslyFocused.focus()", script)
        self.assertIn('event.key === "Escape"', script)
        self.assertIn('event.key !== "Tab"', script)


class SafeLoginRedirectTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user(
            username="next-user",
            password="next-password-123",
        )

    def _login(self, next_url):
        client = Client()
        return client.post(
            reverse("web:account-login"),
            {
                "username": self.user.username,
                "password": "next-password-123",
                "next": next_url,
            },
        )

    def test_safe_local_next_urls_are_allowed(self):
        for next_url in ("/account/", "/match/123/"):
            with self.subTest(next_url=next_url):
                response = self._login(next_url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, next_url)

    def test_external_and_malformed_next_urls_are_rejected(self):
        for next_url in (
            "https://external.example/path",
            "//external.example/path",
            "http://[malformed",
        ):
            with self.subTest(next_url=next_url):
                response = self._login(next_url)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("web:account"))
