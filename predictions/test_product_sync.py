from datetime import datetime, timedelta, timezone as dt_timezone
from copy import deepcopy
from decimal import Decimal
from io import StringIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from football.models import Match, RawMatchData, Season, Team, Tournament
from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
    ApiFootballPredictionSnapshot,
    CanonicalOddsQuote,
    MagicscorePredictionSnapshot,
    OfficialPick,
)
from predictions.services.product_sync import (
    MODEL_VERSION,
    SNAPSHOT_LABEL,
    PUBLIC_ODDS_SECTION,
    PREMATCH_ACK_LABEL,
    PREMATCH_INJURY_SECTION,
    PREMATCH_PREDICTION_SECTION,
    PREMATCH_PRODUCT_SCHEMA_VERSION,
    PREMATCH_V7_ENV,
    build_product_context_payload,
    build_product_payload,
    import_product_payload,
    write_product_payload,
)


class ProductSyncContextTests(TestCase):
    def setUp(self):
        self.v7_env = patch.dict(os.environ, {PREMATCH_V7_ENV: "0"})
        self.v7_env.start()
        self.addCleanup(self.v7_env.stop)
        self.now = timezone.now().replace(microsecond=0)
        self.tournament = Tournament.objects.create(name="Sync Test League")
        self.season = Season.objects.create(
            tournament=self.tournament,
            name="2026",
        )
        self.home = Team.objects.create(name="Current Home")
        self.away = Team.objects.create(name="Current Away")
        self.history_opponent = Team.objects.create(name="History Opponent")
        self.old_opponent = Team.objects.create(name="Old Opponent")
        self.unrelated_home = Team.objects.create(name="Unrelated Home")
        self.unrelated_away = Team.objects.create(name="Unrelated Away")

        self.product_match = self.make_match(
            self.home,
            self.away,
            days=0,
            hours=2,
            status="scheduled",
        )
        self.outside_raw_past_match = self.make_match(
            self.home,
            self.away,
            days=-2,
            status="scheduled",
        )
        self.outside_raw_future_match = self.make_match(
            self.away,
            self.home,
            days=10,
            status="scheduled",
        )
        self.history_match = self.make_match(
            self.history_opponent,
            self.home,
            days=-100,
        )
        self.too_old_match = self.make_match(
            self.home,
            self.old_opponent,
            days=-400,
        )
        self.unrelated_match = self.make_match(
            self.unrelated_home,
            self.unrelated_away,
            days=-50,
        )

        self.h2h_matches = []
        for index, age_days in enumerate((500, 600, 700, 800, 900, 1000)):
            home, away = (
                (self.away, self.home)
                if index % 2
                else (self.home, self.away)
            )
            self.h2h_matches.append(
                self.make_match(home, away, days=-age_days)
            )

        self.current_raw = self.make_raw(self.product_match)
        self.make_raw(self.outside_raw_past_match)
        self.make_raw(self.outside_raw_future_match)
        self.make_raw(self.history_match)

        self.current_prediction = self.make_prediction(self.product_match)
        self.history_prediction = self.make_prediction(self.history_match)
        self.current_odds = ApiFootballOddsSnapshot.objects.create(
            match=self.product_match,
            fixture_id="sync-test-fixture",
            snapshot_label="T24",
            kickoff=self.product_match.start_timestamp,
            captured_at=self.product_match.start_timestamp - timedelta(hours=3),
            hours_to_kickoff=3.0,
            available=True,
            bookmaker_count=1,
            bet_count=1,
        )
        self.current_pick = OfficialPick.objects.create(
            match=self.product_match,
            prediction_snapshot=self.current_prediction,
            odds_snapshot=self.current_odds,
            selection_version=OfficialPick.SELECTION_VERSION_V1,
            selected_outcome="H",
            model_probability=.60,
            bookmaker_odds=1.80,
            market_fair_probability=.55,
            edge=.05,
            bookmaker_count=1,
            selected_at=self.now,
        )

    def make_match(
        self,
        home,
        away,
        *,
        days,
        hours=0,
        status="finished",
    ):
        finished = status == "finished"
        return Match.objects.create(
            tournament=self.tournament,
            season=self.season,
            home_team=home,
            away_team=away,
            start_timestamp=self.now + timedelta(days=days, hours=hours),
            status=status,
            home_score=1 if finished else None,
            away_score=0 if finished else None,
        )

    def make_raw(self, match):
        return RawMatchData.objects.create(
            match=match,
            provider="api_football",
            data_type=RawMatchData.DataType.EVENT,
            data={"response": []},
        )

    def make_prediction(self, match):
        generated_at = match.start_timestamp - timedelta(hours=3)
        return MagicscorePredictionSnapshot.objects.create(
            match=match,
            model_version=MODEL_VERSION,
            snapshot_label=SNAPSHOT_LABEL,
            kickoff=match.start_timestamp,
            generated_at=generated_at,
            data_cutoff=generated_at,
            artifact_fit_cutoff=generated_at - timedelta(days=100),
            p_home=.60,
            p_draw=.22,
            p_away=.18,
            predicted_outcome="H",
            confidence=.60,
            high_confidence=False,
            hc_threshold=.745,
            ad_p_home=.60,
            ad_p_draw=.22,
            ad_p_away=.18,
            ad_lambda_home=1.5,
            ad_lambda_away=.9,
            sos_p_home=.59,
            sos_p_draw=.23,
            sos_p_away=.18,
            sos_lambda_home=1.4,
            sos_lambda_away=.9,
            direct_p_home=.60,
            direct_p_draw=.22,
            direct_p_away=.18,
        )

    def section_rows(self, payload, label):
        return payload["sections"][label]["rows"]

    def section_ids(self, payload, label):
        return {row["id"] for row in self.section_rows(payload, label)}

    def build_fast(self):
        return build_product_payload(
            now=self.now,
            past_days=3,
            future_days=14,
        )

    def build_context(self):
        return build_product_context_payload(
            now=self.now,
            past_days=3,
            future_days=14,
            history_days=365,
            h2h_limit=5,
        )

    def test_fast_payload_contains_only_product_window_matches(self):
        payload = self.build_fast()
        match_ids = self.section_ids(payload, "football.Match")
        self.assertEqual(
            match_ids,
            {
                self.product_match.pk,
                self.outside_raw_past_match.pk,
                self.outside_raw_future_match.pk,
            },
        )
        self.assertNotIn(self.history_match.pk, match_ids)

    def test_additive_import_does_not_remove_older_existing_matches(self):
        payload = self.build_fast()
        older_id = self.history_match.pk

        import_product_payload(payload)

        self.assertTrue(Match.objects.filter(pk=older_id).exists())

    def test_45_day_product_window_includes_distant_canonical_fixture(self):
        distant = self.make_match(
            self.home,
            self.away,
            days=44,
            status="scheduled",
        )

        short_payload = build_product_payload(
            now=self.now,
            past_days=3,
            future_days=14,
        )
        release_payload = build_product_payload(
            now=self.now,
            past_days=3,
            future_days=45,
        )

        self.assertNotIn(
            distant.pk,
            self.section_ids(short_payload, "football.Match"),
        )
        self.assertIn(
            distant.pk,
            self.section_ids(release_payload, "football.Match"),
        )

    def test_complete_kyiv_window_includes_late_day_14_across_dst(self):
        now = datetime(2026, 10, 24, 20, 30, tzinfo=dt_timezone.utc)
        late_day_14 = self.make_match(
            self.home,
            self.away,
            days=0,
            status="scheduled",
        )
        late_day_14.start_timestamp = datetime(
            2026, 11, 7, 21, 30, tzinfo=dt_timezone.utc
        )
        late_day_14.save(update_fields=["start_timestamp"])

        rolling_payload = build_product_payload(
            now=now,
            past_days=3,
            future_days=14,
        )
        complete_days_payload = build_product_payload(
            now=now,
            past_days=3,
            future_days=14,
            future_calendar_timezone="Europe/Kyiv",
        )

        self.assertNotIn(
            late_day_14.pk,
            self.section_ids(rolling_payload, "football.Match"),
        )
        self.assertIn(
            late_day_14.pk,
            self.section_ids(complete_days_payload, "football.Match"),
        )
        self.assertEqual(
            complete_days_payload["window"]["end"],
            datetime(2026, 11, 7, 22, 0, tzinfo=dt_timezone.utc),
        )

    def test_fast_raw_and_predictions_remain_bounded(self):
        payload = self.build_fast()
        raw_match_ids = {
            row["match_id"]
            for row in self.section_rows(payload, "football.RawMatchData")
        }
        prediction_match_ids = {
            row["match_id"]
            for row in self.section_rows(
                payload,
                "predictions.MagicscorePredictionSnapshot",
            )
        }
        self.assertEqual(raw_match_ids, {self.product_match.pk})
        self.assertEqual(prediction_match_ids, {self.product_match.pk})
        self.assertEqual(
            self.section_ids(payload, "predictions.ApiFootballOddsSnapshot"),
            {self.current_odds.pk},
        )
        self.assertEqual(
            self.section_ids(payload, "predictions.OfficialPick"),
            {self.current_pick.pk},
        )

    def test_fast_payload_exports_supported_official_pick_versions(self):
        v2_pick = OfficialPick.objects.create(
            match=self.product_match,
            prediction_snapshot=self.current_prediction,
            odds_snapshot=self.current_odds,
            selection_version=OfficialPick.SELECTION_VERSION_V2,
            selected_outcome="H",
            model_probability=.61,
            bookmaker_odds=1.82,
            market_fair_probability=.55,
            edge=.06,
            bookmaker_count=1,
            selected_at=self.now + timedelta(seconds=1),
        )

        payload = self.build_fast()

        self.assertEqual(
            self.section_ids(
                payload,
                "predictions.OfficialPick",
            ),
            {
                self.current_pick.pk,
                v2_pick.pk,
            },
        )
        self.assertEqual(
            self.section_ids(
                payload,
                "predictions.ApiFootballOddsSnapshot",
            ),
            {self.current_odds.pk},
        )

    def test_context_team_history_is_scoped_and_bounded(self):
        payload = self.build_context()
        match_ids = self.section_ids(payload, "football.Match")
        self.assertIn(self.history_match.pk, match_ids)
        self.assertNotIn(self.too_old_match.pk, match_ids)
        self.assertNotIn(self.unrelated_match.pk, match_ids)
        self.assertNotIn(self.product_match.pk, match_ids)
        self.assertNotIn(
            self.unrelated_home.pk,
            self.section_ids(payload, "football.Team"),
        )

    def test_context_h2h_is_symmetric_and_keeps_newest_five(self):
        payload = self.build_context()
        match_ids = self.section_ids(payload, "football.Match")
        newest_five = {match.pk for match in self.h2h_matches[:5]}
        self.assertTrue(newest_five.issubset(match_ids))
        self.assertNotIn(self.h2h_matches[5].pk, match_ids)
        self.assertIn(self.h2h_matches[0].pk, match_ids)
        self.assertIn(self.h2h_matches[1].pk, match_ids)
        self.assertEqual(payload["context"]["product_pair_count"], 1)
        self.assertEqual(payload["context"]["h2h_match_count"], 5)
        self.assertEqual(
            payload["context"]["deep_h2h_only_match_count"],
            5,
        )

    def test_context_noncanonical_sections_are_empty(self):
        payload = self.build_context()
        for label in (
            "football.RawMatchData",
            "football.TournamentStandings",
            "predictions.ApiFootballOddsSnapshot",
            "predictions.MagicscorePredictionSnapshot",
            "predictions.OfficialPick",
        ):
            self.assertEqual(self.section_rows(payload, label), [], label)

    def test_context_import_is_supported_and_idempotent(self):
        payload = self.build_context()

        OfficialPick.objects.all().delete()
        MagicscorePredictionSnapshot.objects.all().delete()
        ApiFootballOddsSnapshot.objects.all().delete()
        RawMatchData.objects.all().delete()
        Match.objects.all().delete()
        Season.objects.all().delete()
        Tournament.objects.all().delete()
        Team.objects.all().delete()

        first = import_product_payload(payload)
        second = import_product_payload(payload)

        self.assertEqual(
            first["football.Match"]["created"],
            len(payload["sections"]["football.Match"]["rows"]),
        )
        self.assertEqual(
            Match.objects.count(),
            len(payload["sections"]["football.Match"]["rows"]),
        )
        self.assertTrue(
            all(
                result["created"] == 0 and result["updated"] == 0
                for result in second.values()
            )
        )


    def _quote_for_product(self, match=None, *, provider="api_football",
                           captured=None, selection="HOME"):
        match = match or self.product_match
        return CanonicalOddsQuote.objects.create(
            match=match, provider=provider,
            bookmaker="book-a", snapshot_label="M20_T1",
            period="FULL_TIME", market_family="RESULT_1X2",
            team_scope="NONE", line=None, selection=selection,
            decimal_odds=Decimal("2.10"), source_market_id="1",
            captured_at=captured or self.now - timedelta(hours=1),
            source_snapshot_key=f"{provider}:source:test:{match.pk}",
            source_event_id=str(match.pk),
            source_provenance={"raw_full": "DO_NOT_SEND_TO_VPS"},
            normalizer_version="test-v1",
        )

    def test_product_ships_current_normalized_odds_without_official_pick(self):
        # A pre-match quote for an otherwise ordinary fixture must reach
        # the site even when NO OfficialPick exists.
        quote = self._quote_for_product(match=self.outside_raw_future_match)
        old = self._quote_for_product(match=self.outside_raw_future_match,
                                     provider="beton_altenar",
                                     captured=self.now - timedelta(days=5))
        discarded = self._quote_for_product(match=self.outside_raw_future_match,
                                            provider="oddspapi")
        payload = self.build_fast()
        section = payload["sections"][PUBLIC_ODDS_SECTION]
        self.assertIn(quote.pk, {row["id"] for row in section["rows"]})
        self.assertNotIn(old.pk, {row["id"] for row in section["rows"]})
        self.assertNotIn(discarded.pk, {row["id"] for row in section["rows"]})
        self.assertNotIn("source_provenance", section["fields"])
        self.assertNotIn("oddspapi_snapshot_id", section["fields"])
        self.assertTrue(all("raw_full" not in str(row) for row in section["rows"]))

    def test_optional_quote_section_is_idempotent_and_legacy_compatible(self):
        quote = self._quote_for_product()
        payload = self.build_fast()
        self.assertIn(quote.pk, {
            row["id"] for row in payload["sections"][PUBLIC_ODDS_SECTION]["rows"]
        })
        quote_pk = quote.pk
        quote.delete()
        first = import_product_payload(payload)
        second = import_product_payload(payload)
        self.assertEqual(first[PUBLIC_ODDS_SECTION]["created"], 1)
        self.assertEqual(second[PUBLIC_ODDS_SECTION]["created"], 0)
        self.assertEqual(second[PUBLIC_ODDS_SECTION]["updated"], 0)
        self.assertEqual(
            CanonicalOddsQuote.objects.get(pk=quote_pk).source_provenance, {}
        )
        # The upgraded importer remains compatible with a genuine legacy v5
        # payload, which cannot claim delivery of v7 prematch sections.
        del payload["sections"][PUBLIC_ODDS_SECTION]
        self.assertEqual(payload["schema_version"], 5)
        self.assertNotIn(PREMATCH_PREDICTION_SECTION, payload["sections"])
        self.assertNotIn(PREMATCH_INJURY_SECTION, payload["sections"])
        result = import_product_payload(payload)
        self.assertNotIn(PUBLIC_ODDS_SECTION, result)
        self.assertNotIn(PREMATCH_ACK_LABEL, result)

    def test_quote_import_rejects_mutation_of_existing_snapshot(self):
        quote = self._quote_for_product()
        payload = self.build_fast()
        section = payload["sections"][PUBLIC_ODDS_SECTION]
        row = next(r for r in section["rows"] if r["id"] == quote.pk)
        row["decimal_odds"] = Decimal("1.55")
        with self.assertRaisesRegex(RuntimeError, "Immutable prediction drift"):
            import_product_payload(payload)
        self.assertEqual(CanonicalOddsQuote.objects.get(pk=quote.pk).decimal_odds,
                         quote.decimal_odds)

    def test_schema_v7_requires_sections_and_returns_explicit_prematch_ack(self):
        captured = self.product_match.start_timestamp - timedelta(hours=4)
        ApiFootballPredictionSnapshot.objects.create(
            match=self.product_match,
            fixture_id="provider-fixture",
            snapshot_label="T24",
            kickoff=self.product_match.start_timestamp,
            captured_at=captured,
            hours_to_kickoff=4,
            available=True,
            home_probability=.5,
            draw_probability=.3,
            away_probability=.2,
        )
        ApiFootballInjurySnapshot.objects.create(
            match=self.product_match,
            fixture_id="provider-fixture",
            snapshot_label="T24",
            kickoff=self.product_match.start_timestamp,
            captured_at=captured,
            hours_to_kickoff=4,
            available=True,
            injury_count=2,
        )
        default_payload = self.build_fast()
        self.assertEqual(default_payload["schema_version"], 5)
        self.assertNotIn(PREMATCH_PREDICTION_SECTION, default_payload["sections"])
        self.assertNotIn(PREMATCH_INJURY_SECTION, default_payload["sections"])
        default_result = import_product_payload(default_payload)
        self.assertNotIn(PREMATCH_ACK_LABEL, default_result)

        with patch.dict(os.environ, {PREMATCH_V7_ENV: "1"}):
            payload = self.build_fast()
        self.assertEqual(payload["schema_version"], PREMATCH_PRODUCT_SCHEMA_VERSION)
        result = import_product_payload(payload)
        ack = result[PREMATCH_ACK_LABEL]
        self.assertEqual(ack["status"], "success")
        self.assertEqual(ack["schema_version"], 7)
        self.assertEqual(ack["prediction_source"], 1)
        self.assertEqual(ack["injury_source"], 1)
        repeated = import_product_payload(payload)
        self.assertEqual(repeated[PREMATCH_ACK_LABEL]["status"], "success")
        self.assertEqual(
            ApiFootballPredictionSnapshot.objects.filter(
                match=self.product_match,
            ).count(),
            1,
        )
        self.assertEqual(
            ApiFootballInjurySnapshot.objects.filter(
                match=self.product_match,
            ).count(),
            1,
        )

        with TemporaryDirectory() as directory:
            path = Path(directory) / "product.json.gz"
            write_product_payload(payload, path)
            output = StringIO()
            call_command("import_magicscore_product", input=str(path), stdout=output)
        self.assertIn(
            "PREMATCH_T48_ACK schema=7 predictions=1 injuries=1 result=success",
            output.getvalue(),
        )

        missing = deepcopy(payload)
        del missing["sections"][PREMATCH_INJURY_SECTION]
        mislabeled = deepcopy(payload)
        mislabeled["schema_version"] = 5
        with self.assertRaisesRegex(RuntimeError, "require schema v7"):
            import_product_payload(mislabeled)

        with patch.dict(os.environ, {PREMATCH_V7_ENV: "1"}):
            with self.assertRaisesRegex(RuntimeError, "requires both prematch sections"):
                import_product_payload(missing)
            # An opt-in v7 error remains v7. There is no implicit v5 fallback.
            self.assertEqual(self.build_fast()["schema_version"], 7)

    def test_archive_schema_v6_ignores_prematch_v7_opt_in(self):
        with patch.dict(os.environ, {PREMATCH_V7_ENV: "1"}):
            payload = build_product_payload(
                now=self.now,
                past_days=3,
                future_days=14,
                archive_after_id=0,
            )
        self.assertEqual(payload["schema_version"], 6)
        self.assertNotIn(PREMATCH_PREDICTION_SECTION, payload["sections"])
        self.assertNotIn(PREMATCH_INJURY_SECTION, payload["sections"])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "provider.json.gz"
            write_product_payload(payload, path)
            output = StringIO()
            call_command("import_magicscore_product", input=str(path), stdout=output)
        self.assertIn(
            "PRODUCT_SYNC_ACK schema=6 kind=product_snapshot_v1 result=success",
            output.getvalue(),
        )

    def test_invalid_prematch_v7_flag_fails_closed(self):
        with patch.dict(os.environ, {PREMATCH_V7_ENV: "yes"}):
            with self.assertRaisesRegex(RuntimeError, "must be 0 or 1"):
                self.build_fast()

    def test_both_senders_default_v5_and_forbid_automatic_v7_fallback(self):
        for relative in (
            "scripts/magicscore_product_sync_push.sh",
            "scripts/magicscore_full_product_from_delivery.sh",
        ):
            script = Path(relative).read_text()
            self.assertIn(
                'MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED:-0', script, relative,
            )
            self.assertIn(
                'export MAGICSCORE_PREMATCH_PRODUCT_V7_ENABLED="$PREMATCH_V7"',
                script,
                relative,
            )
            self.assertIn("PREMATCH_T48_ACK schema=7", script, relative)
            self.assertIn("no v5 fallback", script, relative)

    def test_provider_v6_ack_precedes_each_cursor_commit(self):
        provider = Path("scripts/magicscore_provider_archive_push.sh").read_text()
        ack = "PRODUCT_SYNC_ACK schema=6 kind=provider_archive_delta_v1 result=success"
        self.assertIn(ack, provider)
        self.assertLess(provider.index(ack), provider.index('mv -f "$pointer" "$stream_cursor_file"'))
        full = Path("scripts/magicscore_full_product_from_delivery.sh").read_text()
        self.assertIn("require separate Product Sync invocations", full)
        self.assertIn(
            "PRODUCT_SYNC_ACK schema=6 kind=product_snapshot_v1 result=success",
            full,
        )
