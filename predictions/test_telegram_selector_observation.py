import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import predictions.services.telegram_selector_observation as obs


class TelegramSelectorObservationTests(
    unittest.TestCase
):
    def setUp(self):
        self.old_root = obs.ROOT
        self.temp = tempfile.TemporaryDirectory()
        obs.ROOT = Path(self.temp.name)

        self.freeze = obs.freeze_observation(
            source_commit="source123",
            product_base_commit="base123",
        )

    def tearDown(self):
        obs.ROOT = self.old_root
        self.temp.cleanup()

    def snapshot(self, pk=10):
        return SimpleNamespace(
            pk=pk,
            id=pk,
            match_id=1000 + pk,
            kickoff=datetime(
                2026,
                10,
                1,
                12,
                0,
                tzinfo=timezone.utc,
            ),
            generated_at=datetime(
                2026,
                10,
                1,
                8,
                0,
                tzinfo=timezone.utc,
            ),
            model_version=(
                "magicscore_1x2_v0.9.1"
            ),
            snapshot_label="PROSPECTIVE",
            predicted_outcome="H",
            confidence=0.71,
            high_confidence=False,
        )

    def market(self):
        return {
            "odds": 1.82,
            "odds_snapshot": (
                SimpleNamespace(
                    pk=55,
                    captured_at=datetime(
                        2026,
                        10,
                        1,
                        10,
                        0,
                        tzinfo=timezone.utc,
                    ),
                    snapshot_label="M20_T1",
                )
            ),
        }

    def subscriber(self):
        return SimpleNamespace(
            pk=3,
            is_admin=False,
        )

    def test_freeze_integrity(self):
        freeze = obs.load_freeze()

        self.assertEqual(
            freeze["source_commit"],
            "source123",
        )

        self.assertEqual(
            freeze["sha256"],
            self.freeze["sha256"],
        )

    def test_qualified_selected_are_append_only(
        self,
    ):
        snapshot = self.snapshot()
        market = self.market()

        kwargs = {
            "subscriber": self.subscriber(),
            "plan": "plus",
            "eligible": [
                (snapshot, market),
            ],
            "selected": [
                (snapshot, market),
            ],
            "now": datetime.now(
                timezone.utc
            ),
            "daily_limit": None,
            "already_sent": None,
            "remaining": None,
        }

        self.assertTrue(
            obs.observe_selection_safe(
                **kwargs
            )
        )

        obs.observe_selection_safe(
            **kwargs
        )

        events = obs.checked_events()

        self.assertEqual(
            len(events),
            2,
        )

        self.assertEqual(
            {
                row["stage"]
                for row in events
            },
            {
                "QUALIFIED",
                "SELECTED",
            },
        )

    def test_quota_can_leave_qualified_unselected(
        self,
    ):
        snapshot = self.snapshot()

        obs.observe_selection_safe(
            subscriber=self.subscriber(),
            plan="free",
            eligible=[
                (
                    snapshot,
                    self.market(),
                )
            ],
            selected=[],
            now=datetime.now(
                timezone.utc
            ),
            daily_limit=3,
            already_sent=3,
            remaining=0,
        )

        events = obs.checked_events()

        self.assertEqual(
            len(events),
            1,
        )
        self.assertEqual(
            events[0]["stage"],
            "QUALIFIED",
        )
        self.assertFalse(
            events[0]["selected"]
        )

    def test_send_transition(self):
        snapshot = self.snapshot()

        subscriber = self.subscriber()

        delivery = SimpleNamespace(
            pk=88,
            subscriber_id=subscriber.pk,
            subscriber=subscriber,
            snapshot=snapshot,
        )

        obs.observe_send_attempt_safe(
            deliveries=[delivery],
            plan="plus",
            odds_by_delivery={
                88: 1.82,
            },
        )

        obs.observe_sent_safe(
            delivery=delivery,
            plan="plus",
            access="plus_trial_promo",
            odds=1.82,
            sent_at=datetime.now(
                timezone.utc
            ),
            message_id=777,
        )

        stages = {
            row["stage"]
            for row in obs.checked_events()
        }

        self.assertEqual(
            stages,
            {
                "SEND_ATTEMPTED",
                "SENT",
            },
        )

    def test_no_freeze_means_no_observation(
        self,
    ):
        Path(
            obs.ROOT,
            "freeze.json",
        ).unlink()

        added = obs.append_event(
            {
                "stage": "QUALIFIED",
                "subscriber_id": 1,
                "snapshot_id": 2,
            }
        )

        self.assertFalse(added)

    def test_report_is_read_only(self):
        before = obs.read_events()

        report = obs.build_report()

        after = obs.read_events()

        self.assertEqual(
            before,
            after,
        )

        self.assertIn(
            "PROSPECTIVE OBSERVATION ONLY",
            report,
        )


if __name__ == "__main__":
    unittest.main()
