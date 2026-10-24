"""PFL event promotion: official timeline glyphs + roster proof + product fallback."""
from datetime import timedelta
from tempfile import TemporaryDirectory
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


def incident_card(minute, *incidents):
    """Source-real PFL nested rows: one icon and 1-2 people per incident."""
    summary = "".join(
        f'<span class="{icon}"></span>' for icon, *_ in incidents
    )
    expanded = "".join(
        '<div class="row d-flex px-1 align-items-center">'
        '<div class="col-auto">' + minute + '</div>'
        '<div class="col-auto"><span class="' + icon + '"></span></div>'
        '<div class="col">'
        + "".join('<div class="row">' + name + '</div>' for name in names)
        + '</div></div>'
        for icon, *names in incidents
    )
    return (
        '<div class="d-block position-absolute timeline_card">'
        '<div class="rounded-3"><div class="small text-muted">' + minute
        + '</div><div class="icon-group">' + summary + '</div></div>'
        '<div class="expanded d-none">' + expanded + '</div></div>'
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

    def test_source_verified_red_card_enforces_on_pitch_state_and_score(self):
        self._scored_fixture(1, 0)
        xi = match_lineup_response(self.link, official_print(home_score=1, away_score=0))
        timeline = (
            "<html><body>"
            + card("11", "icon-red", "Другий Богдан")
            + card("31", "icon-yellow", "Перший Богдан")
            + card("60", "icon-ball", "Перший Андрій")
            + card("65", "icon-change", "Другий Денис", "Запасний Андрій")
            + "</body></html>"
        )
        rows = match_event_response(self.link, timeline, xi)
        self.assertEqual(len(rows), 4)
        self.assertEqual(
            [(r["time"]["elapsed"], r["type"], r["detail"])
             for r in rows],
            [(11, "Card", "Red Card"), (31, "Card", "Yellow Card"),
             (60, "Goal", "Normal Goal"), (65, "subst", "Substitution")],
        )
        self.assertEqual(rows[0]["player"]["name"], "Другий Богдан")
        self.assertEqual(rows[0]["team"]["name"], "Чернігів")
        display = _build_events(rows, self.match, {})
        self.assertEqual((display[0]["kind"], display[0]["icon"]),
                         ("red-card", "🟥"))
        self.assertEqual(display[2]["goal_score"], "1:0")

        # A later caution, goal, or substitution involving the dismissed
        # player makes the whole official record invalid.
        for incident in (
            card("64", "icon-yellow", "Другий Богдан"),
            card("64", "icon-ball", "Другий Богдан"),
            card("64", "icon-change", "Другий Богдан", "Запасний Андрій"),
        ):
            with self.subTest(incident=incident[:90]):
                invalid = timeline.replace("</body>", incident + "</body>")
                with self.assertRaisesRegex(
                    ValueError, "not verified on pitch|substitution direction not verified"
                ):
                    match_event_response(self.link, invalid, xi)

        with self.assertRaises(ValueError):
            match_event_response(
                self.link,
                timeline.replace("</body>",
                                 card("11", "icon-red", "Другий Богдан") + "</body>"),
                xi,
            )
        with self.assertRaisesRegex(ValueError, "Unknown official timeline icon"):
            match_event_response(
                self.link, timeline.replace("icon-red", "icon-own-goal"), xi,
            )

    def test_verified_red_postmatch_raw_is_projected_as_v3(self):
        self._scored_fixture(1, 0)
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=1, away_score=0)},
        )
        index = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": (
                "<html><body>"
                + card("11", "icon-red", "Другий Богдан")
                + card("60", "icon-ball", "Перший Андрій")
                + "</body></html>"
            )},
        )
        result = project_events(
            apply=True, limit=1, native_match_ids=["16198"]
        )
        self.assertEqual((result["ready"], result["saved"], result["http"]),
                         (1, 1, 0))
        projected = RawMatchData.objects.get(
            match=self.match, provider="pfl_official", data_type="event",
        )
        self.assertEqual(projected.data["_source"]["snapshot_id"], index.pk)
        self.assertEqual(projected.data["_source"]["source_normalizer"],
                         "pfl_postmatch_timeline_v7")
        public = _verified_pfl_event_rows(self.match)
        self.assertEqual([(r["type"], r["detail"]) for r in public],
                         [("Card", "Red Card"), ("Goal", "Normal Goal")])

    def test_16734_mixed_own_goal_and_substitution_card_is_two_events(self):
        # Source-realistic PFL 16734: combined 69' own goal by a defender,
        # plus an unrelated substitution in the SAME official timeline card.
        # 79' goal brings the other team level (1:1).
        self._scored_fixture(1, 1)
        xi = match_lineup_response(
            self.link, official_print(home_score=1, away_score=1),
        )
        mixed = card(
            "69", "icon-autogoal", "Перший Андрій",
            "Перший Георгій", "Резервний Олег",
        )
        # Two visible incident glyphs, one expanded pane of player rows.
        mixed = mixed.replace(
            '<span class="icon-autogoal">',
            '<span class="icon-autogoal"><span class="icon-change"></span>',
        )
        html = (
            "<html><body>"
            + mixed
            + card("79", "icon-ball", "Резервний Олег")
            + "</body></html>"
        )
        rows = match_event_response(self.link, html, xi)
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            [(e["time"]["elapsed"], e["detail"], e["team"]["name"])
             for e in rows],
            [(69, "Own Goal", "Нива"),
             (69, "Substitution", "Нива"),
             (79, "Normal Goal", "Нива")],
        )
        self.assertEqual(rows[0]["player"]["name"], "Перший Андрій")
        self.assertEqual(rows[1]["assist"]["name"], "Резервний Олег")
        rendered = _build_events(rows, self.match, {})
        self.assertEqual(rendered[0]["side"], "home")
        self.assertEqual(rendered[0]["goal_score"], "0:1")
        self.assertEqual(rendered[2]["goal_score"], "1:1")

        # Missing the later equalizer must reject the entire protocol.
        with self.assertRaisesRegex(ValueError, "contradict verified final score"):
            match_event_response(self.link, "<html>" + mixed + "</html>", xi)

        # The scorer must be on the field at 69'. Unrecognized mixed glyphs
        # or ambiguous group sizes must reject everything.
        invalid = html.replace("Перший Андрій", "Резервний Олег")
        with self.assertRaises(ValueError):
            match_event_response(self.link, invalid, xi)
        with self.assertRaisesRegex(ValueError, "Unknown official timeline icon"):
            match_event_response(
                self.link, html.replace("icon-change", "icon-red"), xi,
            )
        with self.assertRaisesRegex(ValueError, "Ambiguous official timeline players"):
            match_event_response(
                self.link, html.replace(
                    '<div class="row">Резервний Олег</div>', ""
                ), xi,
            )

    def test_16635_standalone_own_goal_credits_opposite_team(self):
        # PFL 16635: 0:1, source 51', API minute 52'.
        self._scored_fixture(0, 1)
        printable = official_print(home_score=0, away_score=1).replace(
            "<div>1 Перший Андрій</div>",
            "<div>1 Перший Принс Чісом</div>",
        )
        xi = match_lineup_response(self.link, printable)
        html = ("<html><body>"
                + card("51", "icon-autogoal", "Перший Принс Чісом")
                + "</body></html>")
        rows = match_event_response(self.link, html, xi)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["team"]["name"], "Нива")
        self.assertEqual(rows[0]["player"]["name"], "Перший Принс Чісом")
        self.assertEqual(rows[0]["detail"], "Own Goal")
        rendered = _build_events(rows, self.match, {})
        self.assertEqual(rendered[0]["side"], "home")
        self.assertEqual(rendered[0]["goal_score"], "0:1")
        with self.assertRaisesRegex(ValueError, "contradict verified final score"):
            self._scored_fixture(1, 0)
            match_event_response(
                self.link, html,
                match_lineup_response(
                    self.link,
                    official_print(home_score=1, away_score=0).replace(
                        "<div>1 Перший Андрій</div>",
                        "<div>1 Перший Принс Чісом</div>",
                    )
                ),
            )

    def test_v4_own_goal_projection_and_source_validation(self):
        self._scored_fixture(0, 1)
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=0, away_score=1)},
        )
        index = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": (
                "<html><body>" +
                card("51", "icon-autogoal", "Перший Андрій") +
                "</body></html>"
            )},
        )
        outcome = project_events(
            apply=True, limit=1, native_match_ids=["16198"],
        )
        self.assertEqual((outcome["ready"], outcome["saved"], outcome["http"]),
                         (1, 1, 0))
        row = RawMatchData.objects.get(
            match=self.match, provider="pfl_official", data_type="event",
        )
        self.assertEqual(row.data["_source"]["snapshot_id"], index.pk)
        self.assertEqual(row.data["_source"]["source_normalizer"],
                         "pfl_postmatch_timeline_v7")
        displayed = _verified_pfl_event_rows(self.match)
        self.assertEqual([(e["type"], e["detail"]) for e in displayed],
                         [("Goal", "Own Goal")])
        # v3 provenance cannot claim source-verified own goals.
        row.data["_source"]["source_normalizer"] = "pfl_postmatch_timeline_v3"
        row.save(update_fields=["data"])
        self.assertEqual(_verified_pfl_event_rows(self.match), [])

    def test_v5_individual_incident_rows_in_mixed_source_cards(self):
        # Official 16182/16195: simultaneous substitution and caution.
        # Official 16172/16183: scorer cautioned same minute.
        self._scored_fixture(1, 0)
        fixture = (
            "<html><body>"
            + incident_card("60",
                ("icon-change", "Перший Андрій", "Резервний Олег"),
                ("icon-yellow", "Другий Богдан"))
            + incident_card("70",
                ("icon-ball", "Резервний Олег"),
                ("icon-yellow", "Резервний Олег"))
            + "</body></html>"
        )
        xi = match_lineup_response(
            self.link, official_print(home_score=1, away_score=0),
        )
        rows = match_event_response(self.link, fixture, xi)
        self.assertEqual(
            [(r["time"]["elapsed"], r["detail"], r["player"]["name"])
             for r in rows],
            [(60, "Substitution", "Перший Андрій"),
             (60, "Yellow Card", "Другий Богдан"),
             (70, "Normal Goal", "Резервний Олег"),
             (70, "Yellow Card", "Резервний Олег")],
        )
        self.assertEqual(rows[0]["assist"]["name"], "Резервний Олег")
        self.assertEqual(len(_build_events(rows, self.match, {})), 4)

    def test_v5_long_native_names_in_source_XI_and_timeline(self):
        self._scored_fixture(1, 0)
        print_html = official_print(home_score=1, away_score=0)
        print_html = print_html.replace(
            "1 Перший Андрій", "1 Да Сілва Кошта Віктор Уго",
        ).replace(
            "12 Резервний Олег", "12 Александріно Де Ліма Луїс Жорже",
        )
        xi = match_lineup_response(self.link, print_html)
        self.assertEqual(
            xi[0]["startXI"][0]["player"]["name"],
            "Да Сілва Кошта Віктор Уго",
        )
        self.assertEqual(
            xi[0]["substitutes"][0]["player"]["name"],
            "Александріно Де Ліма Луїс Жорже",
        )
        fixture = (
            "<html><body>"
            + incident_card("21", (
                "icon-ball", "Да Сілва Кошта Віктор Уго",
            ))
            + incident_card("46", (
                "icon-change", "Да Сілва Кошта Віктор Уго",
                "Александріно Де Ліма Луїс Жорже",
            ))
            + incident_card("65", (
                "icon-yellow", "Александріно Де Ліма Луїс Жорже",
            ))
            + "</body></html>"
        )
        rows = match_event_response(self.link, fixture, xi)
        self.assertEqual(
            [r["detail"] for r in rows],
            ["Normal Goal", "Substitution", "Yellow Card"],
        )
        self.assertEqual(rows[1]["assist"]["name"],
                         "Александріно Де Ліма Луїс Жорже")

    def test_v5_two_substitutions_and_two_cards_with_shared_minutes(self):
        printable = grouped_print()
        xi = match_lineup_response(self.link, printable)
        fixture = (
            "<html><body>"
            + incident_card("46",
                ("icon-change", "Перший Андрій", "Резервний Олег"),
                ("icon-change", "Перший Богдан", "Резервний Денис"))
            + incident_card("82",
                ("icon-yellow", "Другий Богдан"),
                ("icon-yellow", "Резервний Олег"))
            + "</body></html>"
        )
        rows = match_event_response(self.link, fixture, xi)
        self.assertEqual(len(rows), 4)
        self.assertEqual([r["detail"] for r in rows],
                         ["Substitution", "Substitution",
                          "Yellow Card", "Yellow Card"])
        self.assertEqual([r["player"]["name"] for r in rows],
                         ["Перший Андрій", "Перший Богдан",
                          "Другий Богдан", "Резервний Олег"])

    def test_v5_unsupported_icons_and_wrong_roster_remain_blocked(self):
        xi = self.lineups
        for glyph in ("icon-invented",):
            with self.subTest(glyph=glyph), self.assertRaisesRegex(
                ValueError, "Unknown official timeline icon"
            ):
                match_event_response(
                    self.link,
                    "<html>" + incident_card(
                        "45", ("icon-yellow", "Другий Богдан"),
                        (glyph, "Другий Георгій"),
                    ) + "</html>",
                    xi,
                )
        with self.assertRaisesRegex(ValueError, "name absent"):
            match_event_response(
                self.link,
                "<html>" + incident_card(
                    "65", ("icon-yellow", "Вигаданий Гравець"),
                ) + "</html>",
                xi,
            )

    def test_v7_off_field_yellow_is_verified_roster_only(self):
        # PFL 16724 source page shows warnings involving substitutions.
        # Cautioning a nominated reserve or substituted-out player is legal,
        # but goals, penalties and other on-field actions still need pitch proof.
        bench = "<html>" + card("12", "icon-yellow", "Резервний Олег") + "</html>"
        events = match_event_response(self.link, bench, self.lineups)
        self.assertEqual([(x["type"], x["detail"], x["player"]["name"])
                          for x in events],
                         [("Card", "Yellow Card", "Резервний Олег")])
        timeline = (
            "<html><body>"
            + card("46", "icon-change", "Перший Андрій", "Резервний Олег")
            + card("65", "icon-yellow", "Перший Андрій")
            + "</body></html>"
        )
        events = match_event_response(self.link, timeline, self.lineups)
        self.assertEqual([r["detail"] for r in events],
                         ["Substitution", "Yellow Card"])
        with self.assertRaisesRegex(ValueError, "not verified on pitch"):
            match_event_response(
                self.link,
                timeline.replace("</body>",
                    card("76", "icon-ball", "Перший Андрій") + "</body>"),
                self.lineups,
            )
        with self.assertRaisesRegex(ValueError, "name absent"):
            match_event_response(
                self.link, "<html>" + card(
                    "20", "icon-yellow", "Вигаданий Гравець") + "</html>",
                self.lineups,
            )

    def test_v7_source_specific_halftime_mirror_is_at_most_four_exact_cautions(self):
        self.link.external_match_id = "16644"
        self.link.save(update_fields=["external_match_id"])
        repeated = card("45+10", "icon-yellow", "Другий Богдан")
        for count in (2, 3, 4):
            result = match_event_response(
                self.link, "<html>" + repeated * count + "</html>", self.lineups,
            )
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["time"],
                             {"elapsed": 45, "extra": 10})
        with self.assertRaisesRegex(ValueError, "Duplicate official"):
            match_event_response(
                self.link, "<html>" + repeated * 5 + "</html>",
                self.lineups,
            )
        # Ordinary first-half boundary mirror policy remains max TWO.
        self.link.external_match_id = "16198"
        self.link.save(update_fields=["external_match_id"])
        with self.assertRaisesRegex(ValueError, "Duplicate official"):
            match_event_response(
                self.link, "<html>" + repeated * 3 + "</html>",
                self.lineups,
            )

    def test_v7_impossible_90_plus_99_stays_blocked_not_guessed(self):
        # PFL official /game/index/16195 incorrectly publishes 90+99
        # despite a 90+4 end-of-match display. Never replace it with 90+4.
        with self.assertRaisesRegex(ValueError, "outside football bounds"):
            match_event_response(
                self.link,
                "<html>" + card("90+99", "icon-yellow", "Другий Богдан") + "</html>",
                self.lineups,
            )

    def test_v6_missed_penalty_is_never_a_goal_even_with_rebound(self):
        from web.services.match_center import _event_kind
        self._scored_fixture(1, 0)
        lineups = match_lineup_response(
            self.link, official_print(home_score=1, away_score=0)
        )
        # PFL 16184 has missed penalty + scorer in one same-minute card.
        # A failed attempt adds ZERO goals; the subsequent ball adds ONE.
        html = (
            "<html><body>" + incident_card(
                "89", ("icon-ball-miss", "Перший Андрій"),
                ("icon-ball", "Перший Андрій"),
            ) + "</body></html>"
        )
        rows = match_event_response(self.link, html, lineups)
        self.assertEqual([r["detail"] for r in rows],
                         ["Missed Penalty", "Normal Goal"])
        self.assertEqual([_event_kind(r) for r in rows],
                         ["missed-penalty", "goal"])
        rendered = _build_events(rows, self.match, {})
        self.assertEqual(rendered[0]["icon"], "✕")
        self.assertFalse(rendered[0].get("goal_score"))
        self.assertEqual(rendered[1]["goal_score"], "1:0")
        self.assertEqual(len(rows), 2)
        # If a missed penalty were credited, score check would fail.
        with self.assertRaisesRegex(ValueError, "contradict verified final score"):
            match_event_response(
                self.link,
                "<html>" + incident_card(
                    "89", ("icon-ball", "Перший Андрій"),
                    ("icon-ball", "Перший Богдан"),
                ) + "</html>",
                lineups,
            )

    def test_v6_zero_http_saved_raw_missed_penalty_provenance(self):
        self._scored_fixture(0, 0)
        print_snap = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=0, away_score=0)},
        )
        index_snap = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": "<html><body>" + incident_card(
                "45", ("icon-ball-miss", "Другий Богдан")
            ) + "</body></html>"},
        )
        RawMatchData.objects.create(
            match=self.match, provider="pfl_official", data_type="lineups",
            data={"response": self.lineups, "_source": {
                "provider": "pfl_official", "snapshot_id": print_snap.pk,
                "normalizer": "verified_multisource_match_center_v1",
                "source_normalizer": PRINT_VERSION,
            }},
        )
        from provider_data.management.commands.recover_pfl_saved_events_v6 import recover
        from predictions.services.product_sync import read_product_payload
        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("No HTTP allowed in saved RAW recovery")
        ):
            preview = recover()
            self.assertEqual((preview["ready"], preview["http"]), (1, 0))
            applied = recover(apply=True, output_dir=tmp)
            self.assertEqual((applied["saved"], applied["http"]), (1, 0))
            self.assertEqual(applied["recovered_match_ids"], [self.match.pk])
            payload = read_product_payload(applied["delta_packages"][0])
            official = [
                row for row in payload["sections"]["football.RawMatchData"]["rows"]
                if row["provider"] == "pfl_official"
                and row["data_type"] == "event"
            ]
            self.assertEqual(len(official), 1)
            self.assertEqual(official[0]["data"]["_source"]["source_normalizer"],
                             "pfl_postmatch_timeline_v7")
            self.assertEqual(official[0]["data"]["response"][0]["detail"],
                             "Missed Penalty")
            self.assertEqual(recover(apply=True, output_dir=tmp)["saved"], 0)
        self.assertEqual(
            [row["detail"] for row in _verified_pfl_event_rows(self.match)],
            ["Missed Penalty"],
        )

    def test_v5_official_second_yellow_is_red_only_after_prior_yellow(self):
        # PFL 16630: Kantur's 7' caution and 71' dismissal verified
        # by the official league match report (2026-09-19).
        xi = self.lineups
        timeline = (
            "<html><body>"
            + incident_card("7", ("icon-yellow", "Другий Богдан"))
            + incident_card("71", ("icon-cards", "Другий Богдан"),
                            ("icon-change", "Перший Андрій",
                             "Резервний Олег"))
            + "</body></html>"
        )
        events = match_event_response(self.link, timeline, xi)
        self.assertEqual([e["detail"] for e in events],
                         ["Yellow Card", "Red Card", "Substitution"])
        self.assertEqual(events[1]["comments"], "Second yellow card")
        self.assertEqual(events[1]["player"]["name"], "Другий Богдан")
        with self.assertRaisesRegex(ValueError, "lacks first official yellow"):
            match_event_response(
                self.link,
                "<html>" + incident_card(
                    "71", ("icon-cards", "Другий Богдан"),
                ) + "</html>",
                xi,
            )
        with self.assertRaisesRegex(ValueError, "not verified on pitch"):
            match_event_response(
                self.link, timeline.replace(
                    "</body>",
                    incident_card("82", ("icon-yellow", "Другий Богдан"))
                    + "</body>",
                ), xi,
            )

    def test_v5_provenance_acceptance_requires_score_and_official_names(self):
        self._scored_fixture(1, 0)
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=1, away_score=0)},
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": "<html><body>" +
                     incident_card("30", ("icon-ball", "Перший Андрій"))
                     + incident_card("55", ("icon-yellow", "Другий Андрій"),
                                     ("icon-yellow", "Перший Богдан"))
                     + "</body></html>"},
        )
        result = project_events(
            apply=True, native_match_ids=["16198"], limit=1,
        )
        self.assertEqual((result["saved"], result["http"]), (1, 0))
        typed = RawMatchData.objects.get(
            match=self.match, provider="pfl_official", data_type="event",
        )
        self.assertEqual(typed.data["_source"]["source_normalizer"],
                         "pfl_postmatch_timeline_v7")
        self.assertEqual(len(_verified_pfl_event_rows(self.match)), 3)

    def test_v5_zero_http_bulk_recovery_idempotent_and_exact_product_delta(self):
        from provider_data.management.commands.recover_pfl_saved_events_v5 import recover
        from predictions.services.product_sync import read_product_payload

        printable = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=0, away_score=0)},
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": "<html><body>"
                     + incident_card("70",
                                     ("icon-yellow", "Другий Богдан"),
                                     ("icon-yellow", "Перший Андрій"))
                     + "</body></html>"},
        )
        RawMatchData.objects.create(
            match=self.match, provider="pfl_official", data_type="lineups",
            data={"response": self.lineups, "_source": {
                "provider": "pfl_official",
                "snapshot_id": printable.pk,
                "snapshot_fetched_at": printable.fetched_at.isoformat(),
                "normalizer": "verified_multisource_match_center_v1",
                "source_normalizer": PRINT_VERSION,
            }},
        )
        with TemporaryDirectory() as tmp, patch(
            "provider_data.management.commands.collect_pfl_postmatch_protocols.urlopen",
            side_effect=AssertionError("Offline recovery MUST NOT use provider HTTP")
        ):
            preview = recover()
            self.assertEqual((preview["ready"], preview["http"]), (1, 0))
            applied = recover(apply=True, output_dir=tmp)
            self.assertEqual((applied["saved"], applied["http"]), (1, 0))
            self.assertEqual(applied["recovered_match_ids"], [self.match.id])
            self.assertEqual(len(applied["delta_packages"]), 1)
            payload = read_product_payload(applied["delta_packages"][0])
            source_rows = [
                row for row in payload["sections"]["football.RawMatchData"]["rows"]
                if row["provider"] == "pfl_official"
                and row["data_type"] == "event"
            ]
            self.assertEqual(len(source_rows), 1)
            self.assertEqual(source_rows[0]["data"]["_source"]["source_normalizer"],
                             "pfl_postmatch_timeline_v7")
            repeated = recover(apply=True, output_dir=tmp)
            self.assertEqual(repeated["saved"], 0)
            self.assertEqual(repeated["delta_packages"], [])
        self.assertEqual(
            [r["detail"] for r in _verified_pfl_event_rows(self.match)],
            ["Yellow Card", "Yellow Card"],
        )

    def test_targeted_offline_projection_rejects_invalid_ids(self):
        for invalid in ([], ["1", "1"], ["a"], ["0"], ["01"],
                        ["1/2"], ["1", "2", "3"]):
            with self.subTest(ids=invalid):
                with self.assertRaisesRegex(ValueError, "unique numeric"):
                    project_events(native_match_ids=invalid)
        preview = project_events(native_match_ids=["99999999"], limit=1)
        self.assertEqual(preview["seen"], 0)
        self.assertEqual(preview["http"], 0)

    def test_yellow_after_substitution_is_valid_for_verified_off_field_player(self):
        # A substituted-out, still roster-verified player can receive a
        # caution. This must not authorize on-field actions after exit.
        official_index = (
            '<html><body>'
            + card("46", "icon-change", "Перший Андрій", "Резервний Олег")
            + card("90+4", "icon-yellow", "Перший Андрій")
            + '</body></html>'
        )
        rows = match_event_response(self.link, official_index, self.lineups)
        self.assertEqual(
            [(r["detail"], r["player"]["name"]) for r in rows],
            [("Substitution", "Перший Андрій"),
             ("Yellow Card", "Перший Андрій")],
        )
        with self.assertRaisesRegex(ValueError, "not verified on pitch"):
            match_event_response(
                self.link, official_index.replace(
                    '</body>', card("90+5", "icon-ball-miss", "Перший Андрій")
                    + '</body>',
                ), self.lineups,
            )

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

    def _scored_fixture(self, home, away):
        self.match.home_score = home
        self.match.away_score = away
        self.match.save(update_fields=["home_score", "away_score"])
        self.link.source_home_score = home
        self.link.source_away_score = away
        self.link.save(update_fields=["source_home_score", "source_away_score"])

    def test_scored_match_goals_penalty_and_three_token_name(self):
        self._scored_fixture(3, 3)
        printable = official_print(home_score=3, away_score=3).replace(
            "<div>12 Резервний Олег</div>",
            "<div>12 Резервний Фарук Ікенна</div>",
        )
        lineups = match_lineup_response(self.link, printable)
        self.assertEqual(
            lineups[0]["substitutes"][0]["player"]["name"],
            "Резервний Фарук Ікенна",
        )
        official_html = (
            "<html><body>"
            + card("7", "icon-ball", "Другий Андрій")
            + card("15", "icon-ball", "Перший Андрій")
            + card("22", "icon-ball", "Перший Богдан")
            + card("56", "icon-ball-plus", "Перший Вадим")
            + card("59", "icon-yellow", "Перший Вадим")
            + card("74", "icon-change", "Перший Георгій",
                   "Резервний Фарук Ікенна")
            + card("79", "icon-ball", "Другий Богдан")
            + card("86", "icon-ball", "Другий Вадим")
            + "</body></html>"
        )
        events = match_event_response(self.link, official_html, lineups)
        goals = [e for e in events if e["type"] == "Goal"]
        self.assertEqual(len(goals), 6)
        self.assertEqual(
            [(e["team"]["name"], e["detail"]) for e in goals],
            [("Чернігів", "Normal Goal"), ("Нива", "Normal Goal"),
             ("Нива", "Normal Goal"), ("Нива", "Penalty"),
             ("Чернігів", "Normal Goal"), ("Чернігів", "Normal Goal")],
        )
        self.assertEqual(events[5]["assist"]["name"], "Резервний Фарук Ікенна")
        with self.assertRaisesRegex(ValueError, "contradict verified final score"):
            match_event_response(
                self.link, official_html.replace(
                    card("86", "icon-ball", "Другий Вадим"), ""
                ), lineups
            )
        with self.assertRaisesRegex(ValueError, "Unknown official timeline icon"):
            match_event_response(
                self.link, official_html.replace("icon-ball-plus", "icon-ball-minus"),
                lineups,
            )

    def test_1_2_score_and_duplicate_first_half_stoppage_yellow(self):
        self._scored_fixture(1, 2)
        xi = match_lineup_response(self.link, official_print(home_score=1, away_score=2))
        html = (
            "<html><body>"
            + card("41", "icon-ball", "Перший Андрій")
            + card("45+1", "icon-yellow", "Перший Богдан")
            + card("31", "icon-yellow", "Другий Георгій")
            # Real PFL 16201 renders the same 45+1 caution in two half-columns.
            + card("45+1", "icon-yellow", "Перший Богдан")
            + card("72", "icon-ball", "Другий Андрій")
            + card("90+1", "icon-ball", "Другий Богдан")
            + "</body></html>"
        )
        events = match_event_response(self.link, html, xi)
        self.assertEqual(len(events), 5)
        self.assertEqual(sum(e["type"] == "Goal" for e in events), 3)
        self.assertEqual(sum(e["type"] == "Card" for e in events), 2)
        # A third duplicate is not official half-boundary duplication.
        triple = html.replace("</body>", card(
            "45+1", "icon-yellow", "Перший Богдан"
        ) + "</body>")
        with self.assertRaisesRegex(ValueError, "Duplicate official timeline event"):
            match_event_response(self.link, triple, xi)

    def test_scored_saved_raw_promotes_only_complete_goals(self):
        self._scored_fixture(1, 2)
        official = (
            "<html><body>"
            + card("7", "icon-ball", "Другий Андрій")
            + card("41", "icon-ball", "Перший Андрій")
            + card("90+1", "icon-ball", "Другий Богдан")
            + "</body></html>"
        )
        ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="lineups", phase="postmatch",
            endpoint="/game/print/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official_print(home_score=1, away_score=2)},
        )
        index = ProviderRawSnapshot.objects.create(
            provider=self.provider, capability="events", phase="postmatch",
            endpoint="/game/index/16198", external_match_id="16198",
            semantic_status="success", http_status=200,
            fetched_at=timezone.now(), collector_version=PRINT_VERSION,
            payload={"html": official},
        )
        result = project_events(apply=True, limit=1)
        self.assertEqual(result["saved"], 1)
        data = RawMatchData.objects.get(
            match=self.match, provider="pfl_official", data_type="event"
        ).data
        self.assertEqual(data["_source"]["snapshot_id"], index.pk)
        self.assertEqual(data["_source"]["source_normalizer"], "pfl_postmatch_timeline_v7")
        self.assertEqual(
            [e["detail"] for e in _verified_pfl_event_rows(self.match)],
            ["Normal Goal", "Normal Goal", "Normal Goal"],
        )

    def test_unknown_glyph_and_scoreline_are_not_published(self):
        with self.assertRaises(ValueError):
            match_event_response(
                self.link,
                official_index().replace("icon-yellow", "icon-own-goal"),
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
                         "pfl_postmatch_timeline_v7")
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
