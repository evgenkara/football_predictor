"""PFL event promotion: official timeline glyphs + roster proof + product fallback."""
from datetime import timedelta
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from provider_data.models import (
    Provider, ProviderEntityLink, ProviderMatchLink, ProviderRawSnapshot,
)
from provider_data.services.pfl_postmatch_protocol import (
    VERSION as PRINT_VERSION, match_lineup_response,
)
from provider_data.services.pfl_postmatch_events import (
    match_event_response,
)
from provider_data.management.commands.project_pfl_postmatch_protocols import project
from provider_data.management.commands.project_pfl_postmatch_events import project_events
from provider_data.test_pfl_postmatch_protocols import official_print
from web.services.match_center import _verified_pfl_event_rows, _build_events


def card(minute, icon, *names):
    # Matches the real PFL /game/index/16198 structure, including repeated
    # icon in the hidden expanded popup and names in leaf 'row' elements.
    expanded = "".join('<div class="row">' + n + "</div>" for n in names)
    return (
        '<div class="d-block position-absolute timeline_card">'
        '<a role="button" data-bs-toggle="popover">'
        '<div class="rounded-3"><div class="small text-muted">' + minute + '</div>'
        '<div class="position-relative icon-group"><span class="' + icon
        + '"><span class="path1"></span></span></div></div>'
        '<div class="expanded d-none"><div class="row d-flex">'
        '<div class="col-auto">' + minute + '</div>'
        '<div class="col-auto"><span class="' + icon + '"></span></div>'
        '<div class="col">' + expanded + '</div></div></div>'
        '</a></div>'
    )


def official_index():
    # PFL squad widgets repeat substitution details many times. They are
    # NEVER additional timeline events (real fixture had 28 such elements).
    squad_widgets = (
        '<a class="game-squad-substitution" '
        'aria-label="46&#039;: Перший Андрій, Резервний Олег">'
        '<span class="icon-change"></span></a>'
    ) * 28
    return (
        "<html><body>" +
        squad_widgets +
        card("46", "icon-change", "Перший Андрій", "Резервний Олег") +
        card("72", "icon-yellow", "Другий Богдан") +
        # The 46' substitute is on the pitch; the substituted-out starter is not.
        card("90+4", "icon-yellow", "Резервний Олег") +
        "</body></html>"
    )


def grouped_print():
    base = official_print(home_score=0, away_score=0)
    return base.replace(
        "<div>12 Резервний Олег</div>",
        "<div>12 Резервний Олег</div>"
        "<div>13 Резервний Денис</div>"
        "<div>14 Резервний Євген</div>"
        "<div>15 Резервний Іван</div>",
    ).replace(
        "<div>12 Запасний Андрій</div>",
        "<div>12 Запасний Андрій</div>"
        "<div>13 Запасний Богдан</div>"
        "<div>14 Запасний Вадим</div>",
    )


def grouped_index():
    # 8 timeline cards, 10 independently verified football events:
    # two changes at 46', two at 62', three more changes and three yellows.
    return (
        "<html><body>"
        + card("46", "icon-change",
               "Перший Андрій", "Резервний Олег",
               "Перший Богдан", "Резервний Денис")
        + card("59", "icon-change", "Перший Вадим", "Резервний Євген")
        + card("62", "icon-change",
               "Другий Андрій", "Запасний Андрій",
               "Другий Богдан", "Запасний Богдан")
        + card("63", "icon-yellow", "Другий Георгій")
        + card("72", "icon-yellow", "Перший Георгій")
        + card("77", "icon-change", "Перший Денис", "Резервний Іван")
        + card("78", "icon-change", "Другий Вадим", "Запасний Вадим")
        + card("90+4", "icon-yellow", "Запасний Вадим")
        + "</body></html>"
    )


class PFLTimelineTests(TestCase):
    def setUp(self):
        now = timezone.now()
        self.provider = Provider.objects.create(
            slug="pfl_official", name="PFL Official", is_enabled=False,
        )
        h = Team.objects.create(name="Нива")
        a = Team.objects.create(name="Чернігів")
        tournament = Tournament.objects.create(name="Ukraine First League")
        season = Season.objects.create(tournament=tournament, name="2026/27")
        team_ct = ContentType.objects.get_for_model(Team)
        for native, team in (("1170", h), ("1532", a)):
            ProviderEntityLink.objects.create(
                provider=self.provider, entity_type="team",
                external_id=native, canonical_content_type=team_ct,
                canonical_object_id=team.pk, decision="accepted",
                confidence=1.0, evidence={"automated_audit": True},
            )
        self.match = Match.objects.create(
            home_team=h, away_team=a, tournament=tournament, season=season,
            start_timestamp=now - timedelta(days=2),
            status="finished", home_score=0, away_score=0,
        )
        self.link = ProviderMatchLink.objects.create(
            provider=self.provider, match=self.match,
            external_match_id="16198",
            external_home_team_id="1170", external_away_team_id="1532",
            source_home_score=0, source_away_score=0,
            source_kickoff=self.match.start_timestamp,
            is_safe=True, evidence={"automated_checks_passed": True},
        )
        # PFL staging deliberately requires >=2 independently linked
        # canonical fixtures for EACH team identity. A single fabricated
        # fixture cannot pass verified_finished_link(); retain that gate.
        second_match = Match.objects.create(
            home_team=h, away_team=a, tournament=tournament, season=season,
            start_timestamp=now - timedelta(days=3),
            status="finished", home_score=1, away_score=1,
        )
        ProviderMatchLink.objects.create(
            provider=self.provider, match=second_match,
            external_match_id="16197",
            external_home_team_id="1170", external_away_team_id="1532",
            source_home_score=1, source_away_score=1,
            source_kickoff=second_match.start_timestamp,
            is_safe=True, evidence={"automated_checks_passed": True},
        )
        self.print_html = official_print(home_score=0, away_score=0)
        self.lineups = match_lineup_response(self.link, self.print_html)

    def test_official_change_and_yellow_cards_keep_unique_teams_and_extra(self):
        rows = match_event_response(self.link, official_index(), self.lineups)
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [(r["type"], r["time"]["elapsed"], r["time"]["extra"]) for r in rows],
            [("subst", 46, None), ("Card", 72, None), ("Card", 90, 4)],
        )
        self.assertEqual(rows[0]["player"]["name"], "Перший Андрій")
        self.assertEqual(rows[0]["assist"]["name"], "Резервний Олег")
        self.assertEqual(rows[1]["team"]["name"], "Чернігів")
        self.assertTrue(all(r["team"]["id"] is None for r in rows))
        self.assertEqual(rows[-1]["player"]["name"], "Резервний Олег")

    def test_card_after_player_was_substituted_out_fails_closed(self):
        invalid_index = (
            '<html><body>'
            + card("46", "icon-change", "Перший Андрій", "Резервний Олег")
            + card("90+4", "icon-yellow", "Перший Андрій")
            + '</body></html>'
        )
        with self.assertRaisesRegex(ValueError, "not verified on pitch"):
            match_event_response(self.link, invalid_index, self.lineups)

    def test_two_simultaneous_subs_in_one_card_create_two_events(self):
        lineup = match_lineup_response(self.link, grouped_print())
        rows = match_event_response(self.link, grouped_index(), lineup)
        self.assertEqual(len(rows), 10)
        substitutions = [
            (r["time"]["elapsed"], r["player"]["name"], r["assist"]["name"])
            for r in rows if r["type"] == "subst"
        ]
        self.assertEqual(len(substitutions), 7)
        self.assertEqual([minute for minute, _, _ in substitutions],
                         [46, 46, 59, 62, 62, 77, 78])
        yellow = [r for r in rows if r["detail"] == "Yellow Card"]
        self.assertEqual(len(yellow), 3)
        self.assertEqual(yellow[-1]["time"], {"elapsed": 90, "extra": 4})
        # Substitution must alter on-pitch state, allowing a card to
        # the 78' substitute at 90+4.
        self.assertEqual(yellow[-1]["player"]["name"], "Запасний Вадим")

    def test_unknown_glyph_and_scoreline_are_not_published(self):
        with self.assertRaises(ValueError):
            match_event_response(
                self.link,
                official_index().replace("icon-yellow", "icon-red"),
                self.lineups,
            )
        self.match.home_score = 1
        self.match.save(update_fields=["home_score"])
        with self.assertRaises(ValueError):
            match_event_response(self.link, official_index(), self.lineups)

    def test_wrong_substitution_direction_duplicate_and_cross_team_block(self):
        backwards = card("46", "icon-change", "Резервний Олег", "Перший Андрій")
        with self.assertRaises(ValueError):
            match_event_response(self.link, "<html>" + backwards + "</html>", self.lineups)
        other_side = card("46", "icon-change", "Перший Андрій", "Другий Богдан")
        with self.assertRaises(ValueError):
            match_event_response(self.link, "<html>" + other_side + "</html>", self.lineups)
        repeated = card("72", "icon-yellow", "Другий Богдан")
        with self.assertRaises(ValueError):
            match_event_response(
                self.link, "<html>" + repeated + repeated + "</html>", self.lineups
            )

    def test_saved_raw_projects_idempotently_without_http_and_has_public_fallback(self):
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": self.print_html},
        )
        index = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_index()},
        )
        with patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Offline projection must not fetch"),
        ):
            preview = project(apply=False)
            report = project(apply=True)
            retry = project_events(apply=True)
        self.assertEqual(preview["events"]["ready"], 1)
        self.assertEqual(report["events"]["saved"], 1)
        self.assertEqual(retry["unchanged"], 1)
        raw = RawMatchData.objects.get(
            match=self.match, provider="pfl_official", data_type="event",
        )
        self.assertEqual(raw.data["_source"]["snapshot_id"], index.pk)
        self.assertEqual(raw.data["_source"]["source_normalizer"],
                         "pfl_postmatch_timeline_v1")
        self.assertEqual(len(_verified_pfl_event_rows(self.match)), 3)
        view = _build_events(_verified_pfl_event_rows(self.match), self.match, {})
        self.assertEqual(
            [(e["kind"], e["side"], e["minute"]) for e in view],
            [
                ("substitution", "home", "46′"),
                ("yellow-card", "away", "72′"),
                ("yellow-card", "home", "90+4′"),
            ],
        )

    def test_mismatched_print_score_prevents_promotion(self):
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=2, away_score=1)},
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_index()},
        )
        result = project_events(apply=True)
        self.assertEqual(result["blocked"], 1)
        self.assertFalse(
            RawMatchData.objects.filter(provider="pfl_official", data_type="event").exists()
        )
