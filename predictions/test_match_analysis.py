import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from django.utils.translation import gettext, override

from football.models import (
    ExternalTeamId,
    Match,
    Season,
    Team,
    Tournament,
    TournamentStandings,
)
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.match_analysis import (
    build_match_analysis_payload,
)
from predictions.services.product_sync import (
    MODEL_VERSION,
    SNAPSHOT_LABEL,
)


class MatchAnalysisPayloadTests(TestCase):
    def setUp(self):
        self.now = timezone.now()

        # Keep analysis cutoff safely after test-object creation,
        # but still well before target kickoff.
        self.analysis_as_of = (
            self.now + timedelta(hours=2)
        )
        self.kickoff = (
            self.now + timedelta(days=1)
        )

        self.tournament = Tournament.objects.create(
            name="Analysis Test League",
            country_code="ENG",
            raw_data={
                "api_football": {
                    "country": "England",
                }
            },
        )

        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026/27",
        )

        self.home = Team.objects.create(
            name="Analysis Home"
        )
        self.away = Team.objects.create(
            name="Analysis Away"
        )

        ExternalTeamId.objects.create(
            team=self.home,
            provider="api_football",
            external_id="101",
        )
        ExternalTeamId.objects.create(
            team=self.away,
            provider="api_football",
            external_id="202",
        )

        self.match = Match.objects.create(
            home_team=self.home,
            away_team=self.away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=self.kickoff,
            status="scheduled",
        )

    def make_prediction(
        self,
        *,
        match=None,
        generated_at=None,
        model_version=MODEL_VERSION,
        snapshot_label=SNAPSHOT_LABEL,
        outcome="H",
    ):
        match = match or self.match

        generated_at = (
            generated_at
            or self.analysis_as_of
            - timedelta(minutes=30)
        )

        probabilities = {
            "H": (.72, .18, .10),
            "D": (.25, .50, .25),
            "A": (.10, .18, .72),
        }

        p_home, p_draw, p_away = (
            probabilities[outcome]
        )

        confidence = max(
            p_home,
            p_draw,
            p_away,
        )

        return (
            MagicscorePredictionSnapshot.objects.create(
                match=match,
                model_version=model_version,
                snapshot_label=snapshot_label,
                kickoff=match.start_timestamp,
                generated_at=generated_at,
                data_cutoff=generated_at,
                artifact_fit_cutoff=(
                    generated_at
                    - timedelta(days=100)
                ),

                p_home=p_home,
                p_draw=p_draw,
                p_away=p_away,
                predicted_outcome=outcome,
                confidence=confidence,
                high_confidence=(
                    confidence >= .745
                ),
                hc_threshold=.745,

                ad_p_home=p_home,
                ad_p_draw=p_draw,
                ad_p_away=p_away,
                ad_lambda_home=1.7,
                ad_lambda_away=.9,

                sos_p_home=p_home,
                sos_p_draw=p_draw,
                sos_p_away=p_away,
                sos_lambda_home=1.6,
                sos_lambda_away=1.0,

                direct_p_home=p_home,
                direct_p_draw=p_draw,
                direct_p_away=p_away,

                metadata={},
            )
        )

    def make_odds(
        self,
        snapshot,
        *,
        captured_at=None,
    ):
        captured_at = (
            captured_at
            or self.analysis_as_of
            - timedelta(minutes=20)
        )

        return ApiFootballOddsSnapshot.objects.create(
            match=snapshot.match,
            fixture_id=str(snapshot.match_id),
            snapshot_label="T24",
            kickoff=snapshot.kickoff,
            captured_at=captured_at,
            hours_to_kickoff=(
                (
                    snapshot.kickoff
                    - captured_at
                ).total_seconds()
                / 3600.0
            ),
            available=True,
            source_updated_at=captured_at,
            bookmaker_count=4,
            bet_count=1,
            raw_data={"response": []},
        )

    def make_pick(
        self,
        snapshot,
        odds,
        *,
        version=None,
        selected_at=None,
        bookmaker_odds=1.67,
    ):
        return OfficialPick.objects.create(
            match=snapshot.match,
            prediction_snapshot=snapshot,
            odds_snapshot=odds,
            selection_version=(
                version
                or OfficialPick.SELECTION_VERSION_V2
            ),
            selected_outcome="H",
            model_probability=.72,
            bookmaker_odds=bookmaker_odds,
            market_fair_probability=.60,
            edge=.12,
            bookmaker_count=4,
            selected_at=(
                selected_at
                or self.analysis_as_of
                - timedelta(minutes=5)
            ),
            metadata={
                "signal_tier": "HIGH_CONFIDENCE",
            },
        )

    def standings_row(
        self,
        team_id,
        name,
        *,
        rank,
        points,
        form,
    ):
        return {
            "rank": rank,
            "team": {
                "id": team_id,
                "name": name,
                "logo": None,
            },
            "points": points,
            "goalsDiff": (
                8 if rank == 1 else -3
            ),
            "form": form,
            "group": "Analysis Test League",

            "all": {
                "played": 10,
                "win": 6 if rank == 1 else 3,
                "draw": 2,
                "lose": 2 if rank == 1 else 5,
                "goals": {
                    "for": 20 if rank == 1 else 11,
                    "against": 12 if rank == 1 else 14,
                },
            },

            "home": {
                "played": 5,
                "win": 4 if rank == 1 else 2,
                "draw": 1,
                "lose": 0 if rank == 1 else 2,
                "goals": {
                    "for": 12,
                    "against": 5,
                },
            },

            "away": {
                "played": 5,
                "win": 2 if rank == 1 else 1,
                "draw": 1,
                "lose": 2 if rank == 1 else 3,
                "goals": {
                    "for": 8,
                    "against": 7,
                },
            },
        }

    def make_standings(
        self,
        *,
        fetched_at=None,
        data=None,
    ):
        fetched_at = (
            fetched_at
            or self.analysis_as_of
            - timedelta(minutes=30)
        )

        if data is None:
            data = {
                "response": [
                    {
                        "league": {
                            "name": (
                                self.tournament.name
                            ),
                            "standings": [
                                [
                                    self.standings_row(
                                        101,
                                        self.home.name,
                                        rank=1,
                                        points=20,
                                        form="WWDLW",
                                    ),
                                    self.standings_row(
                                        202,
                                        self.away.name,
                                        rank=6,
                                        points=11,
                                        form="LLWDW",
                                    ),
                                ]
                            ],
                        }
                    }
                ]
            }

        return TournamentStandings.objects.create(
            tournament=self.tournament,
            season=self.season,
            provider="api_football",
            league_external_id="999",
            season_external_id="2026",
            fetched_at=fetched_at,
            data=data,
        )

    def make_history(
        self,
        *,
        home,
        away,
        home_score,
        away_score,
        days_ago,
    ):
        return Match.objects.create(
            home_team=home,
            away_team=away,
            tournament=self.tournament,
            season=self.season,
            start_timestamp=(
                self.now
                - timedelta(days=days_ago)
            ),
            status="finished",
            home_score=home_score,
            away_score=away_score,
        )

    def payload(self, *, language="ru"):
        return build_match_analysis_payload(
            self.match,
            analysis_as_of=self.analysis_as_of,
            language=language,
        )

    def test_cutoff_rejects_naive_kickoff_and_post_kickoff(self):
        naive = self.analysis_as_of.replace(
            tzinfo=None
        )

        with self.assertRaisesRegex(
            ValueError,
            "timezone-aware",
        ):
            build_match_analysis_payload(
                self.match,
                analysis_as_of=naive,
            )

        with self.assertRaisesRegex(
            ValueError,
            "before kickoff",
        ):
            build_match_analysis_payload(
                self.match,
                analysis_as_of=self.kickoff,
            )

        with self.assertRaisesRegex(
            ValueError,
            "before kickoff",
        ):
            build_match_analysis_payload(
                self.match,
                analysis_as_of=(
                    self.kickoff
                    + timedelta(seconds=1)
                ),
            )

    def test_prediction_after_analysis_cutoff_is_rejected(self):
        self.make_prediction(
            generated_at=(
                self.analysis_as_of
                + timedelta(minutes=1)
            )
        )

        payload = self.payload()

        self.assertIsNone(
            payload["prediction"]
        )
        self.assertFalse(
            payload["signals"][
                "production_prediction"
            ]
        )
        self.assertIn(
            "prediction_missing",
            payload["data_quality"]["warnings"],
        )

    def test_prediction_at_cutoff_is_allowed(self):
        snapshot = self.make_prediction(
            generated_at=self.analysis_as_of
        )

        payload = self.payload()

        self.assertEqual(
            payload["prediction"]["model_version"],
            MODEL_VERSION,
        )
        self.assertEqual(
            payload["prediction"]["generated_at"],
            snapshot.generated_at.isoformat(),
        )

    def test_payload_is_json_safe_and_excludes_mutable_match_state(self):
        snapshot = self.make_prediction()

        MagicscorePredictionSnapshot.objects.filter(
            pk=snapshot.pk
        ).update(
            settled=True,
            settlement_status="SETTLED",
            actual_outcome="H",
            correct=True,
            home_score=9,
            away_score=0,
            settled_at=self.now,
        )

        self.match.status = "finished"
        self.match.home_score = 9
        self.match.away_score = 0
        self.match.save()

        payload = self.payload()

        json.dumps(
            payload,
            ensure_ascii=False,
        )

        self.assertIsNone(
            payload["match"]["status"]
        )

        self.assertNotIn(
            "score",
            payload["match"],
        )

        for forbidden in (
            "events",
            "statistics",
            "lineups",
            "injuries",
            "arena",
        ):
            self.assertNotIn(
                forbidden,
                payload,
            )

        for forbidden in (
            "settled",
            "settlement_status",
            "actual_outcome",
            "correct",
            "home_score",
            "away_score",
            "result",
        ):
            self.assertNotIn(
                forbidden,
                payload["prediction"],
            )

    def test_history_updated_after_cutoff_is_excluded(self):
        row = self.make_history(
            home=self.home,
            away=self.away,
            home_score=2,
            away_score=0,
            days_ago=10,
        )

        Match.objects.filter(
            pk=row.pk
        ).update(
            updated_at=(
                self.analysis_as_of
                + timedelta(minutes=1)
            )
        )

        payload = self.payload()

        self.assertEqual(
            payload["form"]["home"]["sample_size"],
            0,
        )
        self.assertEqual(
            payload["form"]["away"]["sample_size"],
            0,
        )
        self.assertEqual(
            payload["h2h"]["sample_size"],
            0,
        )

    def test_h2h_orientation_is_target_team_based(self):
        # Historical fixture is reversed:
        # target away is historical home,
        # target home is historical away.
        self.make_history(
            home=self.away,
            away=self.home,
            home_score=1,
            away_score=3,
            days_ago=20,
        )

        self.make_history(
            home=self.home,
            away=self.away,
            home_score=2,
            away_score=2,
            days_ago=10,
        )

        h2h = self.payload()["h2h"]

        self.assertEqual(
            h2h["sample_size"],
            2,
        )
        self.assertEqual(
            h2h["home_team_wins"],
            1,
        )
        self.assertEqual(
            h2h["draws"],
            1,
        )
        self.assertEqual(
            h2h["away_team_wins"],
            0,
        )
        self.assertEqual(
            h2h["home_team_goals"],
            5,
        )
        self.assertEqual(
            h2h["away_team_goals"],
            3,
        )

    def test_pre_cutoff_standings_include_splits(self):
        self.make_standings()

        payload = self.payload()
        standings = payload["standings"]

        self.assertTrue(
            payload["data_quality"][
                "standings_available"
            ]
        )

        self.assertEqual(
            standings["home"]["rank"],
            1,
        )
        self.assertEqual(
            standings["away"]["rank"],
            6,
        )
        self.assertEqual(
            standings["home"][
                "home_split"
            ]["played"],
            5,
        )
        self.assertEqual(
            standings["away"][
                "away_split"
            ]["played"],
            5,
        )

    def test_post_cutoff_standings_are_not_used(self):
        self.make_standings(
            fetched_at=(
                self.analysis_as_of
                + timedelta(minutes=1)
            )
        )

        payload = self.payload()

        self.assertIsNone(
            payload["standings"]
        )
        self.assertFalse(
            payload["data_quality"][
                "standings_available"
            ]
        )
        self.assertIn(
            "standings_after_cutoff",
            payload["data_quality"]["warnings"],
        )

    def test_official_pick_uses_v2_and_exposes_frozen_market_fields(self):
        snapshot = self.make_prediction()
        odds = self.make_odds(snapshot)

        self.make_pick(
            snapshot,
            odds,
            version=(
                OfficialPick.SELECTION_VERSION_V1
            ),
            bookmaker_odds=1.61,
            selected_at=(
                self.analysis_as_of
                - timedelta(minutes=1)
            ),
        )

        current = self.make_pick(
            snapshot,
            odds,
            version=(
                OfficialPick.SELECTION_VERSION_V2
            ),
            bookmaker_odds=1.67,
            selected_at=(
                self.analysis_as_of
                - timedelta(minutes=5)
            ),
        )

        payload = self.payload()
        pick = payload["official_pick"]

        self.assertEqual(
            pick["id"],
            current.pk,
        )
        self.assertEqual(
            pick["frozen_odds"],
            1.67,
        )
        self.assertEqual(
            pick["market_fair_probability"],
            .60,
        )
        self.assertEqual(
            pick["edge"],
            .12,
        )
        self.assertEqual(
            pick["bookmaker_count"],
            4,
        )
        self.assertIsNotNone(
            pick["odds_captured_at"]
        )
        self.assertEqual(
            payload["market"]["scope"],
            "official_pick_selected_outcome",
        )

    def test_official_pick_from_non_product_model_is_rejected(self):
        # A valid production prediction may exist...
        self.make_prediction()

        # ...but a pick tied to an experimental model
        # must never become a product Official Pick.
        shadow = self.make_prediction(
            model_version="experimental_shadow_v1",
        )

        odds = self.make_odds(shadow)
        self.make_pick(shadow, odds)

        payload = self.payload()

        self.assertIsNotNone(
            payload["prediction"]
        )
        self.assertIsNone(
            payload["official_pick"]
        )
        self.assertFalse(
            payload["signals"]["official_pick"]
        )

    def test_official_pick_selected_after_cutoff_is_rejected(self):
        snapshot = self.make_prediction()
        odds = self.make_odds(snapshot)

        self.make_pick(
            snapshot,
            odds,
            selected_at=(
                self.analysis_as_of
                + timedelta(minutes=1)
            ),
        )

        payload = self.payload()

        self.assertIsNone(
            payload["official_pick"]
        )
        self.assertEqual(
            payload["market"]["scope"],
            "none",
        )

    def test_ru_en_uk_labels_use_active_locale(self):
        self.make_prediction()

        labels = {}

        for language in ("ru", "en", "uk"):
            payload = self.payload(
                language=language
            )

            with override(language):
                expected = gettext(
                    "Победа хозяев"
                )

            labels[language] = (
                payload["prediction"][
                    "prediction_label"
                ]
            )

            self.assertEqual(
                labels[language],
                expected,
            )

        # This also catches accidentally hard-coded RU output.
        self.assertGreaterEqual(
            len(set(labels.values())),
            2,
        )

    def test_form_is_limited_to_five_matches(self):
        for index in range(7):
            self.make_history(
                home=(
                    self.home
                    if index % 2 == 0
                    else self.away
                ),
                away=(
                    self.away
                    if index % 2 == 0
                    else self.home
                ),
                home_score=2,
                away_score=1,
                days_ago=10 + index,
            )

        payload = self.payload()

        self.assertEqual(
            payload["form"]["home"][
                "sample_size"
            ],
            5,
        )
        self.assertEqual(
            payload["form"]["away"][
                "sample_size"
            ],
            5,
        )
        self.assertLessEqual(
            payload["h2h"]["sample_size"],
            5,
        )
