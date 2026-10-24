"""Compare Telegram sent-price single cutoffs and causal 1.40-1.49 pairs."""

from collections import Counter
from zoneinfo import ZoneInfo

from django.core.management.base import BaseCommand

from predictions.models import MagicscoreTelegramDelivery
from predictions.services.telegram_odds_policy import (
    compare_policies,
    compare_hybrids,
    report_line,
    valid_price,
)


class Command(BaseCommand):
    help = "Read-only Telegram singles >=1.40/1.50/1.60/1.70 and 2-leg 1.40-1.49 comparison"

    def handle(self, *args, **options):
        tz = ZoneInfo("Europe/Kyiv")
        deliveries = (
            MagicscoreTelegramDelivery.objects
            .filter(prediction_sent_at__isnull=False, subscriber__is_admin=False)
            .exclude(subscriber_id=2)
            .select_related("snapshot")
            .order_by("snapshot_id", "prediction_sent_at", "pk")
        )

        # Earliest successful customer send is the price reference for each pick.
        # Including PENDING/VOID in decision universe prevents settlement leakage.
        earliest = {}
        for delivery in deliveries.iterator(chunk_size=2000):
            earliest.setdefault(delivery.snapshot_id, delivery)

        skipped = Counter()
        decisions = []
        for delivery in earliest.values():
            snap = delivery.snapshot
            if snap.settlement_status not in {"SETTLED", "PENDING", "VOID"}:
                skipped["unknown_settlement"] += 1
                continue
            if not (snap.generated_at <= delivery.prediction_sent_at < snap.kickoff):
                skipped["noncausal_send"] += 1
                continue
            odds = valid_price(delivery.predicted_outcome_odds_at_send)
            if odds is None:
                skipped["missing_or_invalid_send_odds"] += 1
                continue
            if odds < 1.40:
                skipped["below_140"] += 1
                continue
            decisions.append({
                "snapshot_id": snap.pk,
                "match_id": snap.match_id,
                "day": snap.kickoff.astimezone(tz).date().isoformat(),
                "sent_at": delivery.prediction_sent_at,
                "kickoff": snap.kickoff,
                "status": snap.settlement_status,
                "correct": snap.correct,
                "odds": odds,
            })

        stats = compare_policies(decisions)
        hybrids = compare_hybrids(decisions)
        self.stdout.write("MAGICSCORE TELEGRAM ODDS POLICIES — OBSERVED SENT COHORT")
        self.stdout.write(f"unique earliest delivered predictions: {len(earliest)}")
        self.stdout.write(f"eligible priced decisions >=1.40: {len(decisions)}")
        self.stdout.write(f"skipped: {dict(sorted(skipped.items()))}")
        self.stdout.write("Unit: 1 per single / 1 per two-leg pair; price: first customer send")
        self.stdout.write("Hypotheses: cumulative >=1.40, >=1.50, >=1.60, >=1.70")
        self.stdout.write("Pairs: ONLY 1.40<=each leg<1.50, same Kyiv match day,")
        self.stdout.write("       sequential send-time pairing, different matches, combined >=2.00")
        self.stdout.write("Days: day-block bootstrap CI95 is descriptive, not a promotion test")
        self.stdout.write("\nSINGLES — CUMULATIVE, OVERLAPPING COHORTS")
        for threshold in ("1.40", "1.50", "1.60", "1.70"):
            label = f"SINGLE_GE_{threshold}"
            self.stdout.write(report_line(label, stats[label]))
        self.stdout.write("\nSINGLES — NONOVERLAPPING PRICE BANDS")
        for label in ("1.40–<1.50", "1.50–<1.60", "1.60–<1.70", ">=1.70"):
            self.stdout.write(report_line(label, stats[f"BAND_{label}"]))
        self.stdout.write("\nTWO-LEG COUNTERFACTUAL")
        self.stdout.write(report_line("PAIR_140_149_GE200", stats["PAIR_140_149_GE200"]))
        self.stdout.write("\nCOMPLETE HYBRID POLICIES (1u PER SINGLE / PAIR)")
        for cutoff in (150, 160, 170):
            part = hybrids[f"HYBRID_{cutoff}"]
            self.stdout.write(f"[single >= {cutoff / 100:.2f}; pair legs 1.40–<{cutoff / 100:.2f}]")
            for component in ("singles", "pairs", "total"):
                self.stdout.write(report_line(component.upper(), part[component]))
        self.stdout.write("\nLIMITATIONS: only predictions actually sent to customers, not all")
        self.stdout.write("candidate fixtures. Pairing is counterfactual; first-send odds are")
        self.stdout.write("historical references, not executable multi-leg quotes.")
        self.stdout.write("No HTTP, no database writes, no threshold promotion, no live send changes.")
