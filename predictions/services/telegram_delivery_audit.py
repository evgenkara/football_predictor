"""Read-only audit of persisted successful customer prediction deliveries."""

from collections import Counter, defaultdict

from django.utils import timezone

from predictions.models import MagicscoreTelegramDelivery


def _summary(snapshots):
    counts = Counter(snapshot.settlement_status for snapshot in snapshots)
    settled = [snapshot for snapshot in snapshots if snapshot.settlement_status == "SETTLED"]
    wins = sum(snapshot.correct is True for snapshot in settled)
    losses = sum(snapshot.correct is False for snapshot in settled)
    invalid = sum(snapshot.correct is None for snapshot in settled)
    denominator = wins + losses
    return (f"unique={len(snapshots)} pending={counts['PENDING']} settled={len(settled)} "
            f"wins={wins} losses={losses} void={counts['VOID']} invalid={invalid} "
            f"hit_rate={wins / denominator * 100:.2f}%" if denominator else
            f"unique={len(snapshots)} pending={counts['PENDING']} settled={len(settled)} "
            f"wins={wins} losses={losses} void={counts['VOID']} invalid={invalid} hit_rate=N/A")


def build_telegram_sent_audit():
    deliveries = (
        MagicscoreTelegramDelivery.objects
        .filter(prediction_sent_at__isnull=False, subscriber__is_admin=False)
        .exclude(subscriber_id=2)
        .select_related("snapshot")
    )
    rows = list(deliveries)
    snapshots = {row.snapshot_id: row.snapshot for row in rows}
    known_messages = {(row.subscriber_id, row.prediction_message_id)
                      for row in rows if row.prediction_message_id is not None}
    unknown_message_rows = sum(row.prediction_message_id is None for row in rows)
    result_rows = sum(row.result_sent_at is not None for row in rows)
    recipients = len({row.subscriber_id for row in rows})
    by_version = defaultdict(list)
    by_day = defaultdict(list)
    for snapshot in snapshots.values():
        by_version[(snapshot.model_version, snapshot.snapshot_label)].append(snapshot)
        by_day[str(timezone.localtime(snapshot.kickoff).date())].append(snapshot)

    lines = [
        "MAGICSCORE TELEGRAM SENT AUDIT",
        "Scope: customer deliveries with prediction_sent_at set; admin accounts excluded.",
        f"Total Telegram deliveries: {len(rows)}",
        f"Distinct recorded prediction messages: {len(known_messages)}",
        f"Deliveries without a stored message ID: {unknown_message_rows} (message total incomplete)",
        f"Unique predictions: {len(snapshots)}",
        f"Recipients: {recipients}",
        f"Result deliveries marked sent: {result_rows}",
        f"Result deliveries still pending: {len(rows) - result_rows}",
        "Result reply IDs: N/A (not persisted)",
        "FREE/PLUS/PRO at send time: N/A (plan history not persisted)",
        "Failed/skipped sends: N/A (not persisted)",
        "Unique prediction outcomes: " + _summary(list(snapshots.values())),
        "BY STRATEGY / VERSION (unique predictions)",
    ]
    for key in sorted(by_version):
        lines.append(f"  {key[0]} / {key[1]}: {_summary(by_version[key])}")
    lines.append("BY LOCAL MATCH DAY (unique predictions)")
    for day in sorted(by_day):
        lines.append(f"  {day}: {_summary(by_day[day])}")
    return "\n".join(lines)
