"""Read-only audit of persisted successful customer prediction deliveries."""

from collections import Counter, defaultdict
from math import isfinite

from django.utils import timezone

from predictions.models import MagicscoreTelegramDelivery, OfficialPick
from predictions.services.telegram_delivery_policy import current_result_policy_cutoff


BUCKETS = (
    ("<0.50", None, .50),
    ("0.50–<0.60", .50, .60),
    ("0.60–<0.65", .60, .65),
    ("0.65–<0.70", .65, .70),
    ("0.70–<0.745", .70, .745),
    ("0.745–<0.80", .745, .80),
    (">=0.80", .80, None),
)


def _bucket(confidence):
    for name, low, high in BUCKETS:
        if (low is None or confidence >= low) and (high is None or confidence < high):
            return name
    return "N/A"


def _pct(n, d):
    return f"{n / d * 100:.2f}%" if d else "N/A"


def _odds(snapshot, deliveries):
    # One price per unique pick: the earliest successful customer delivery.
    row = min(deliveries, key=lambda item: (item.prediction_sent_at, item.pk))
    value = row.predicted_outcome_odds_at_send
    return value if value is not None and isfinite(value) and value > 1 else None


def _performance(snapshots, grouped):
    pending = sum(s.settlement_status == "PENDING" for s in snapshots)
    void = sum(s.settlement_status == "VOID" for s in snapshots)
    settled = [s for s in snapshots if s.settlement_status == "SETTLED"]
    wins = sum(s.correct is True for s in settled)
    losses = sum(s.correct is False for s in settled)
    invalid = len(settled) - wins - losses
    valid = [(s, _odds(s, grouped[s.pk])) for s in settled if s.correct is not None]
    valid = [(s, odds) for s, odds in valid if odds is not None]
    profit = sum((odds - 1) if s.correct else -1 for s, odds in valid)
    avg = sum(odds for _, odds in valid) / len(valid) if valid else None
    return (f"unique={len(snapshots)} pending={pending} settled={len(settled)} "
            f"wins={wins} losses={losses} void={void} invalid={invalid} "
            f"hit_rate={_pct(wins, wins + losses)} valid_odds={len(valid)} "
            f"avg_odds={avg:.3f} profit={profit:+.2f} ROI={_pct(profit, len(valid))}"
            if valid else
            f"unique={len(snapshots)} pending={pending} settled={len(settled)} "
            f"wins={wins} losses={losses} void={void} invalid={invalid} "
            f"hit_rate={_pct(wins, wins + losses)} valid_odds=0 avg_odds=N/A profit=N/A ROI=N/A")


def build_telegram_sent_audit():
    rows = list(
        MagicscoreTelegramDelivery.objects
        .filter(prediction_sent_at__isnull=False, subscriber__is_admin=False)
        .exclude(subscriber_id=2)
        .select_related("snapshot")
        .prefetch_related("snapshot__official_picks")
    )
    grouped = defaultdict(list)
    for row in rows:
        grouped[row.snapshot_id].append(row)
    snapshots = {row.snapshot_id: row.snapshot for row in rows}
    known_messages = {(row.subscriber_id, row.prediction_message_id)
                      for row in rows if row.prediction_message_id is not None}
    pending_rows = sum(row.snapshot.settlement_status == "PENDING" for row in rows)
    void_rows = sum(row.snapshot.settlement_status == "VOID" for row in rows)
    invalid_rows = sum(row.snapshot.settlement_status == "SETTLED" and row.snapshot.correct is None for row in rows)
    eligible = []
    excluded_legacy = 0
    policy_cutoff = current_result_policy_cutoff()
    for row in rows:
        if row.snapshot.settlement_status != "SETTLED" or row.snapshot.correct is None:
            continue
        official = any(p.selection_version in {OfficialPick.SELECTION_VERSION_V1, OfficialPick.SELECTION_VERSION_V2}
                       for p in row.snapshot.official_picks.all())
        if row.result_sent_at is not None or policy_cutoff is None or row.prediction_sent_at >= policy_cutoff or official:
            eligible.append(row)
        else:
            excluded_legacy += 1
    result_sent = sum(row.result_sent_at is not None for row in eligible)
    sent_rows = [row for row in rows if row.result_sent_at is not None]
    known_reply = [row for row in sent_rows if row.result_reply_to_message_id is not None]
    missing_reply = sum(row.prediction_message_id is not None and
                        row.result_reply_to_message_id is not None and
                        row.result_reply_to_message_id != row.prediction_message_id for row in sent_rows)
    unknown_reply = len(sent_rows) - len(known_reply)
    plans = Counter(row.access_at_send for row in rows if row.access_at_send)
    by_version = defaultdict(list)
    by_day = defaultdict(list)
    by_bucket = defaultdict(list)
    for snapshot in snapshots.values():
        by_version[(snapshot.model_version, snapshot.snapshot_label)].append(snapshot)
        by_day[str(timezone.localtime(snapshot.kickoff).date())].append(snapshot)
        by_bucket[_bucket(snapshot.confidence)].append(snapshot)

    lines = [
        "MAGICSCORE TELEGRAM SENT AUDIT",
        "Scope: successful customer prediction deliveries; admin accounts excluded.",
        f"Total Telegram deliveries: {len(rows)}",
        f"Distinct recorded prediction messages: {len(known_messages)}",
        f"Deliveries without a stored message ID: {sum(row.prediction_message_id is None for row in rows)}",
        f"Unique predictions: {len(snapshots)}",
        f"Recipients: {len({row.subscriber_id for row in rows})}",
        "RESULT DELIVERY — PER RECIPIENT DELIVERY",
        f"Prediction deliveries still unresolved: {pending_rows}",
        f"Settled deliveries eligible for result: {len(eligible)}",
        f"Result delivered: {result_sent}",
        f"Missing result delivery: {len(eligible) - result_sent}",
        f"Result delivery coverage: {_pct(result_sent, len(eligible))}",
        f"Void deliveries: {void_rows} · invalid settled deliveries: {invalid_rows}",
        f"Legacy settled deliveries outside current result policy: {excluded_legacy}",
        "RESULT REPLY — PER SENT RESULT",
        f"Prediction message ID present: {sum(row.prediction_message_id is not None for row in sent_rows)}",
        f"Result message ID present: {sum(row.result_message_id is not None for row in sent_rows)}",
        f"Verified reply reference: {sum(row.prediction_message_id == row.result_reply_to_message_id for row in known_reply)}",
        f"Mismatched reply relation: {missing_reply} · unconfirmed/historical N/A: {unknown_reply}",
        "PLAN AT SEND — PER DELIVERY (prospective only)",
        f"FREE {plans['free']} · PLUS trial/promo {plans['plus_trial_promo']} · PLUS {plans['plus']} · PRO {plans['pro']} · historical N/A {sum(row.plan_at_send is None for row in rows)}",
        "Failed/skipped sends: N/A (attempt and eligibility outcomes not durably recorded)",
        "UNIQUE PREDICTION PERFORMANCE",
        _performance(list(snapshots.values()), grouped),
        "BY CONFIDENCE — UNIQUE TELEGRAM PREDICTIONS",
    ]
    for name, _, _ in BUCKETS:
        lines.append(f"  {name}: {_performance(by_bucket[name], grouped)}")
    lines.append("BY STRATEGY / VERSION (unique predictions)")
    for key in sorted(by_version):
        lines.append(f"  {key[0]} / {key[1]}: {_performance(by_version[key], grouped)}")
    lines.append("BY LOCAL MATCH DAY (unique predictions)")
    for day in sorted(by_day):
        lines.append(f"  {day}: {_performance(by_day[day], grouped)}")
    return "\n".join(lines)
