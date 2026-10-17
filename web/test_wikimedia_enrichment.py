"""Zero-HTTP tests of Wikimedia matching, identity safety, cache and tri-locale UI."""
from unittest.mock import patch

import httpx
from django.core.management import call_command
from django.test import TestCase
from django.utils.translation import override

from provider_data.product_delivery import identity_hash
from provider_data.product_models import ProviderProductEntity
from web.models import WikimediaPlayerEnrichment
from web.services.wikimedia_enrichment import (
    WikimediaBudgetExhausted, WikimediaClient, WikimediaUnavailable,
    cached_enrichment, enrich_one, resolve_enrichment,
)


def item_claim(qid):
    return {"mainsnak": {"datavalue": {"value": {"id": qid}}}, "rank": "normal"}


def date_claim(born):
    return {"mainsnak": {"datavalue": {
        "value": {"time": f"+{born}T00:00:00Z", "precision": 11},
    }}}


def quantity_claim(n):
    return {"datavalue": {"value": {"amount": f"+{n}", "unit": "1"}}}


def player_entity(*, born="1996-12-15", name="Real Footballer", country="Q212"):
    return {
        "labels": {"en": {"value": name}},
        "aliases": {"en": [{"value": name}]},
        "sitelinks": {
            f"{lang}wiki": {"title": f"{name}_{lang}"} for lang in ("ru", "uk", "en")
        },
        "claims": {
            "P31": [item_claim("Q5")],
            "P106": [item_claim("Q937857")],
            "P569": [date_claim(born)],
            "P27": [item_claim(country)],
            "P19": [item_claim("Q111")],
            "P2048": [{"mainsnak": {"datavalue": {
                "value": {"amount": "+1.82", "unit": "http://www.wikidata.org/entity/Q11573"},
            }}}],
            "P2067": [{"mainsnak": {"datavalue": {
                "value": {"amount": "+76", "unit": "http://www.wikidata.org/entity/Q11570"},
            }}}],
            "P54": [{
                **item_claim("Q456"),
                "qualifiers": {
                    "P580": [{"datavalue": {"value": {
                        "time": "+2020-01-01T00:00:00Z", "precision": 9,
                    }}}],
                    "P1350": [quantity_claim(40)],
                    "P1351": [quantity_claim(3)],
                },
            }],
        },
    }


class StubClient:
    def __init__(self, *, birth="1996-12-15", country="Q212",
                 names=("Real Footballer",)):
        self.birth, self.country, self.names = birth, country, names
        self.count = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def search(self, name):
        self.count += 1
        return [{"id": "Q1234"}]

    def entities(self, ids, *, props="labels|aliases|claims|sitelinks"):
        self.count += 1
        if "Q1234" in ids:
            return {"Q1234": player_entity(
                born=self.birth, country=self.country,
            )}
        return {
            "Q212": {"labels": {"en": {"value": "Ukraine"},
                                "ru": {"value": "Украина"}}},
            "Q999": {"labels": {"en": {"value": "Canada"}}},
            "Q111": {"labels": {
                "en": {"value": "Kyiv"},
                "ru": {"value": "Киев"},
                "uk": {"value": "Київ"},
            }},
            "Q456": {"labels": {
                "en": {"value": "Example FC"},
                "ru": {"value": "Пример ФК"},
                "uk": {"value": "Приклад ФК"},
            }},
        }

    def summary(self, lang, title):
        self.count += 1
        return {"type": "standard", "extract": f"Biography text {lang}."}


class WikimediaEnrichmentTests(TestCase):
    def setUp(self):
        self.pid = 701
        self.profile = {
            "player": {
                "name": "Real Footballer",
                "birth_date": "1996-12-15",
                "nationality": "Ukraine",
            },
            "statistics": [{"team": "Example FC", "season": 2024}],
        }
        ProviderProductEntity.objects.create(
            identity_hash=identity_hash(
                "api_football", "player", self.pid, "/players/profiles",
            ),
            provider_slug="api_football", entity_type="player",
            external_id=str(self.pid),
            source_endpoint="/players/profiles",
            source_observation_id=1, source_receipt_id=1,
            observed_at=__import__("django.utils.timezone", fromlist=["now"]).now(),
            raw_sha256="f" * 64,
            data={"player": {
                "id": self.pid, "name": "Real Footballer",
                "birth": {"date": "1996-12-15"},
                "nationality": "Ukraine",
            }},
        )

    def test_verified_identity_and_wikidata_career_are_not_season_stats(self):
        client = StubClient()
        state = enrich_one(self.pid, client=client, profile=self.profile)
        self.assertEqual(state, "verified")
        self.assertEqual(WikimediaPlayerEnrichment.objects.count(), 1)
        row = WikimediaPlayerEnrichment.objects.get(api_player_id=self.pid)
        self.assertEqual(row.wikidata_qid, "Q1234")
        self.assertEqual(row.data["career"][0]["matches"], 40)
        self.assertEqual(row.data["career"][0]["goals"], 3)
        self.assertIsNone(row.data["career"][0]["to"])
        self.assertEqual(row.data["facts"]["height_cm"], 182)
        self.assertEqual(row.data["facts"]["weight_kg"], 76)
        self.assertEqual(set(row.data["biography"]), {"ru", "uk", "en"})

        # All public requests are served from DB, never from Wikimedia.
        with patch("web.services.wikimedia_enrichment.WikimediaClient",
                   side_effect=AssertionError("Outbound page request")):
            for lang, label, text, city in (
                ("ru", "Пример ФК", "Biography text ru", "Киев"),
                ("uk", "Приклад ФК", "Biography text uk", "Київ"),
                ("en", "Example FC", "Biography text en", "Kyiv"),
            ):
                with self.subTest(lang=lang), override(lang):
                    response = self.client.get(
                        f"/player/{self.pid}/", HTTP_ACCEPT_LANGUAGE=lang,
                    )
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, label)
                    self.assertContains(response, text)
                    self.assertContains(response, city)
                    self.assertContains(response, "182 cm")
                    self.assertContains(response, "76 kg")
                    self.assertContains(
                        response, "creativecommons.org/licenses/by-sa/4.0/"
                    )
                    self.assertNotContains(response, "Biography text " + (
                        {"ru": "en", "uk": "ru", "en": "uk"}[lang]
                    ))

    def test_ambiguous_or_wrong_birth_and_country_never_published(self):
        self.assertIsNone(resolve_enrichment(
            self.pid, client=StubClient(birth="1996-12-16"),
            player_profile=self.profile,
        ))
        self.assertIsNone(resolve_enrichment(
            self.pid, client=StubClient(country="Q999"),
            player_profile={**self.profile, "statistics": []},
        ))
        self.assertIsNone(resolve_enrichment(
            self.pid, client=StubClient(),
            player_profile={**self.profile, "player": {
                **self.profile["player"], "name": "Other Footballer",
            }},
        ))
        self.assertEqual(WikimediaPlayerEnrichment.objects.count(), 0)

    def test_nested_player_nationality_validates_without_club_statistics(self):
        # Production command receives player_profile(): personal fields live
        # under "player", unlike statistics which can be empty.
        without_stats = {
            **self.profile, "statistics": [],
        }
        result = resolve_enrichment(
            self.pid, client=StubClient(), player_profile=without_stats,
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["qid"], "Q1234")

        # A Wikidata citizenship disagreement still vetoes publication;
        # a name + date + football occupation is insufficient.
        invalid = resolve_enrichment(
            self.pid, client=StubClient(country="Q999"),
            player_profile=without_stats,
        )
        self.assertIsNone(invalid)

    def test_unmatched_cache_not_used_as_verification(self):
        WikimediaPlayerEnrichment.objects.create(
            api_player_id=self.pid, state="unmatched", wikidata_qid="Q1234",
            data={"qid": "Q1234", "career": [{"name": "Forged"}]},
        )
        self.assertIsNone(cached_enrichment(self.pid, language="ru"))
        self.assertIsNone(cached_enrichment(999, language="ru"))

    def test_manual_command_dry_run_never_calls_external_api(self):
        with patch("web.management.commands.enrich_player_wikimedia.WikimediaClient",
                   side_effect=AssertionError("no network on dry-run")):
            call_command("enrich_player_wikimedia", "--limit", "1")
        self.assertFalse(WikimediaPlayerEnrichment.objects.exists())

    def test_manual_command_apply_populates_cache_once(self):
        api = StubClient()
        with patch(
            "web.management.commands.enrich_player_wikimedia.WikimediaClient",
            return_value=api,
        ):
            call_command(
                "enrich_player_wikimedia", "--apply",
                "--limit", "1", "--max-http", "20",
            )
        saved = WikimediaPlayerEnrichment.objects.get(api_player_id=self.pid)
        self.assertEqual(saved.state, "verified")
        self.assertEqual(saved.wikidata_qid, "Q1234")
        self.assertEqual(api.count, 6)  # search, two entity calls, 3 summaries

        # Repeated command respects freshness and does not re-query Wikimedia.
        other = StubClient()
        with patch(
            "web.management.commands.enrich_player_wikimedia.WikimediaClient",
            return_value=other,
        ):
            call_command(
                "enrich_player_wikimedia", "--apply",
                "--limit", "1", "--max-http", "20",
            )
        self.assertEqual(other.count, 0)

    def test_mediawiki_plaintext_summary_no_page_scraping(self):
        def reply(request):
            self.assertEqual(request.url.host, "uk.wikipedia.org")
            self.assertEqual(request.url.params["action"], "query")
            self.assertEqual(request.url.params["prop"], "extracts")
            self.assertEqual(request.url.params["explaintext"], "1")
            return httpx.Response(200, json={
                "query": {"pages": {"123": {
                    "pageid": 123, "extract": "Українська біографія."
                }}},
            })

        with WikimediaClient(
            max_requests=1, transport=httpx.MockTransport(reply),
        ) as client:
            self.assertEqual(
                client.summary("uk", "Тестовий гравець")["extract"],
                "Українська біографія.",
            )
            self.assertEqual(client.count, 1)
            with self.assertRaises(WikimediaBudgetExhausted):
                client.summary("uk", "Тестовий гравець")

    def test_maxlag_obeys_retry_after_with_bounded_success(self):
        calls = []

        def reply(request):
            calls.append(request.url.path)
            if len(calls) <= 2:
                return httpx.Response(200, headers={"Retry-After": "5"}, json={
                    "error": {"code": "maxlag", "info": "WDQS replica delayed"},
                })
            return httpx.Response(200, json={"search": [{"id": "Q1234"}]})

        with patch(
            "web.services.wikimedia_enrichment.time.sleep",
        ) as sleep, WikimediaClient(
            max_requests=3, transport=httpx.MockTransport(reply),
        ) as client:
            self.assertEqual(client.search("Real Footballer"), [{"id": "Q1234"}])
            self.assertEqual(client.count, 3)
            self.assertEqual(len(calls), 3)
            self.assertEqual([x.args[0] for x in sleep.call_args_list], [5, 10])
            with self.assertRaises(WikimediaBudgetExhausted):
                client.search("Real Footballer")

    def test_maxlag_respects_long_retry_after_without_early_retry(self):
        hits = []

        def reply(request):
            hits.append(1)
            return httpx.Response(200, headers={"Retry-After": "120"}, json={
                "error": {"code": "maxlag", "info": "WDQS delayed"},
            })

        with patch(
            "web.services.wikimedia_enrichment.time.sleep",
        ) as sleep, WikimediaClient(
            max_requests=60, transport=httpx.MockTransport(reply),
        ) as client:
            with self.assertRaisesRegex(WikimediaUnavailable, "Retry-After=120"):
                client.search("Real Footballer")
            self.assertEqual(client.count, 1)
        sleep.assert_not_called()
        self.assertEqual(len(hits), 1)

    def test_persistent_maxlag_stops_after_three_http_attempts(self):
        def reply(request):
            return httpx.Response(200, headers={"Retry-After": "5"}, json={
                "error": {"code": "maxlag", "info": "WDQS delayed"},
            })

        with patch(
            "web.services.wikimedia_enrichment.time.sleep",
        ) as sleep, WikimediaClient(
            max_requests=60, transport=httpx.MockTransport(reply),
        ) as client:
            with self.assertRaisesRegex(WikimediaUnavailable, "attempts=3"):
                client.search("Real Footballer")
            self.assertEqual(client.count, 3)
        self.assertEqual(sleep.call_count, 2)

    def test_maxlag_cannot_exceed_one_request_budget(self):
        def reply(request):
            return httpx.Response(200, headers={"Retry-After": "5"}, json={
                "error": {"code": "maxlag", "info": "WDQS delayed"},
            })

        with patch(
            "web.services.wikimedia_enrichment.time.sleep",
        ) as sleep, WikimediaClient(
            max_requests=1, transport=httpx.MockTransport(reply),
        ) as client:
            with self.assertRaises(WikimediaUnavailable):
                client.search("Real Footballer")
            self.assertEqual(client.count, 1)
        sleep.assert_not_called()

    def test_api_rate_limit_is_not_retried_and_http_budget_is_hard(self):
        def responder(request):
            return httpx.Response(429, headers={"Retry-After": "180"})

        with WikimediaClient(
            max_requests=1, transport=httpx.MockTransport(responder),
        ) as client:
            with self.assertRaisesRegex(WikimediaUnavailable, "Retry-After=180"):
                client.search("Real Footballer")
            self.assertEqual(client.count, 1)
            with self.assertRaises(WikimediaBudgetExhausted):
                client.search("Real Footballer")
            self.assertEqual(client.count, 1)
