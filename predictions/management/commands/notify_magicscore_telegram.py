import os

from django.core.management.base import BaseCommand
from django.utils import timezone

from data_collector.notifications.telegram import TelegramNotifier
from predictions.models import (
    MagicscorePredictionSnapshot,
    MagicscoreTelegramDelivery,
    MagicscoreTelegramSubscriber,
)
from predictions.services.telegram_access import (
    CAP_HIGH_CONFIDENCE,
    CAP_PREDICTIONS_ALL,
    FREE_DAILY_PREDICTION_LIMIT,
    effective_plan,
    has_entitlement,
)


MODEL_VERSION = "magicscore_1x2_v0.9.1"
MAX_MESSAGE_LENGTH = 3500

PUBLIC_BASE_URL = os.getenv(
    "MAGICSCORE_PUBLIC_BASE_URL",
    "https://magicscore.pro",
).rstrip("/")

OUTCOME_LABELS = {
    "H": "П1",
    "D": "X",
    "A": "П2",
}


TEXTS = {
    "uk": {
        "predictions": "⚽ MAGICSCORE — НОВІ ПРОГНОЗИ",
        "results": "🏁 MAGICSCORE — РЕЗУЛЬТАТИ",
        "prediction": "прогноз",
        "probability": "ймовірність",
        "correct": "ПРАВИЛЬНО",
        "wrong": "НЕПРАВИЛЬНО",
        "free_footer": (
            "🔒 FREE: до 3 прогнозів на день.\n"
            "PLUS відкриває всі прогнози та 🔥 High Confidence.\n"
            "/plans — тарифи"
        ),
    },
    "ru": {
        "predictions": "⚽ MAGICSCORE — НОВЫЕ ПРОГНОЗЫ",
        "results": "🏁 MAGICSCORE — РЕЗУЛЬТАТЫ",
        "prediction": "прогноз",
        "probability": "вероятность",
        "correct": "ВЕРНО",
        "wrong": "НЕВЕРНО",
        "free_footer": (
            "🔒 FREE: до 3 прогнозов в день.\n"
            "PLUS открывает все прогнозы и 🔥 High Confidence.\n"
            "/plans — тарифы"
        ),
    },
    "en": {
        "predictions": "⚽ MAGICSCORE — NEW PREDICTIONS",
        "results": "🏁 MAGICSCORE — RESULTS",
        "prediction": "prediction",
        "probability": "probability",
        "correct": "CORRECT",
        "wrong": "WRONG",
        "free_footer": (
            "🔒 FREE: up to 3 predictions per day.\n"
            "PLUS unlocks all predictions and 🔥 High Confidence.\n"
            "/plans — plans"
        ),
    },
}


def lang_for(subscriber):
    code = (subscriber.language_code or "en").lower()
    return code if code in TEXTS else "en"


def send_message(
    bot,
    chat_id,
    text,
    reply_markup=None,
):
    payload = {
        "chat_id": chat_id,
        "text": text,
    }

    if reply_markup:
        payload["reply_markup"] = reply_markup

    bot._request(
        "sendMessage",
        json=payload,
    )


def match_web_url(snapshot, campaign):
    return (
        f"{PUBLIC_BASE_URL}"
        f"/match/{snapshot.match_id}/"
        f"?utm_source=telegram"
        f"&utm_medium=bot"
        f"&utm_campaign={campaign}"
    )


def match_buttons(deliveries, campaign):
    rows = []

    seen_match_ids = set()

    for delivery in deliveries:
        snapshot = delivery.snapshot
        match = snapshot.match

        if match.id in seen_match_ids:
            continue

        seen_match_ids.add(match.id)

        label = (
            f"⚽ {match.home_team.name} — "
            f"{match.away_team.name}"
        )

        # Telegram button labels should remain reasonably short.
        if len(label) > 60:
            label = label[:57] + "..."

        rows.append(
            [
                {
                    "text": label,
                    "url": match_web_url(
                        snapshot,
                        campaign,
                    ),
                }
            ]
        )

    if not rows:
        return None

    return {
        "inline_keyboard": rows,
    }


def kickoff_label(snapshot):
    value = timezone.localtime(snapshot.kickoff)
    return value.strftime("%d.%m %H:%M")


def prediction_line(snapshot, lang, show_high_confidence):
    text = TEXTS[lang]

    hc = (
        "🔥 "
        if show_high_confidence and snapshot.high_confidence
        else ""
    )

    outcome = OUTCOME_LABELS.get(
        snapshot.predicted_outcome,
        snapshot.predicted_outcome,
    )

    return (
        f"{hc}#{snapshot.id} | {kickoff_label(snapshot)}\n"
        f"{snapshot.match}\n"
        f"{text['prediction']}: {outcome} | "
        f"{text['probability']}: {snapshot.confidence:.1%}"
    )


def result_line(snapshot, lang):
    text = TEXTS[lang]

    correct = snapshot.correct is True
    icon = "✅" if correct else "❌"
    verdict = text["correct"] if correct else text["wrong"]

    outcome = OUTCOME_LABELS.get(
        snapshot.predicted_outcome,
        snapshot.predicted_outcome,
    )

    return (
        f"{icon} #{snapshot.id} | {snapshot.match}\n"
        f"{snapshot.home_score}:{snapshot.away_score} | "
        f"{text['prediction']}: {outcome} | {verdict}"
    )


def chunk_rows(heading, rows, footer=None):
    chunks = []
    current_text = heading
    current_deliveries = []

    for delivery, line in rows:
        addition = "\n\n" + line

        footer_size = len(footer or "") + 2

        if (
            current_deliveries
            and (
                len(current_text)
                + len(addition)
                + footer_size
                > MAX_MESSAGE_LENGTH
            )
        ):
            chunks.append(
                (current_text, current_deliveries)
            )
            current_text = heading + "\n\n" + line
            current_deliveries = [delivery]
        else:
            current_text += addition
            current_deliveries.append(delivery)

    if current_deliveries:
        if footer:
            current_text += "\n\n" + footer

        chunks.append(
            (current_text, current_deliveries)
        )

    return chunks


def free_predictions_sent_today(subscriber):
    today = timezone.localdate()

    return (
        MagicscoreTelegramDelivery.objects
        .filter(
            subscriber=subscriber,
            prediction_sent_at__isnull=False,
            prediction_sent_at__date=today,
        )
        .count()
    )


class Command(BaseCommand):
    help = (
        "Send Magicscore predictions/results "
        "to active Telegram subscribers."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
        )

    def handle(self, *args, **options):
        token = os.getenv(
            "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN"
        )

        if not token:
            raise SystemExit(
                "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN "
                "is not configured"
            )

        dry_run = options["dry_run"]

        subscribers = list(
            MagicscoreTelegramSubscriber.objects
            .filter(is_active=True)
            .order_by("id")
        )

        self.stdout.write(
            f"active subscribers: {len(subscribers)}"
        )

        for subscriber in subscribers:
            self.process_subscriber(
                token=token,
                subscriber=subscriber,
                dry_run=dry_run,
            )

    def process_subscriber(
        self,
        token,
        subscriber,
        dry_run,
    ):
        lang = lang_for(subscriber)
        plan = effective_plan(subscriber)

        bot = TelegramNotifier(
            token=token,
            chat_id=str(subscriber.chat_id),
        )

        now = timezone.now()

        snapshots = list(
            MagicscorePredictionSnapshot.objects
            .filter(
                id__gt=subscriber.start_after_snapshot_id,
                model_version=MODEL_VERSION,
                kickoff__gt=now,
            )
            .select_related("match")
            .order_by("kickoff", "id")
        )

        # Do not offer a snapshot again if it was already delivered.
        delivered_snapshot_ids = set(
            MagicscoreTelegramDelivery.objects
            .filter(
                subscriber=subscriber,
                prediction_sent_at__isnull=False,
            )
            .values_list(
                "snapshot_id",
                flat=True,
            )
        )

        candidates = [
            snapshot
            for snapshot in snapshots
            if snapshot.id not in delivered_snapshot_ids
        ]

        is_unlimited = has_entitlement(
            subscriber,
            CAP_PREDICTIONS_ALL,
        )

        if is_unlimited:
            selected = candidates

        else:
            already_sent = free_predictions_sent_today(
                subscriber
            )

            remaining = max(
                0,
                FREE_DAILY_PREDICTION_LIMIT
                - already_sent,
            )

            today = timezone.localdate()

            todays_candidates = [
                snapshot
                for snapshot in candidates
                if timezone.localtime(
                    snapshot.kickoff
                ).date() == today
            ]

            # Free receives the strongest currently available
            # predictions for matches taking place today.
            todays_candidates.sort(
                key=lambda snapshot: (
                    -snapshot.confidence,
                    snapshot.kickoff,
                    snapshot.id,
                )
            )

            selected = todays_candidates[:remaining]

            self.stdout.write(
                f"user={subscriber.telegram_user_id} "
                f"free quota="
                f"{already_sent}/"
                f"{FREE_DAILY_PREDICTION_LIMIT} "
                f"remaining={remaining}"
            )

        prediction_rows = []

        show_high_confidence = has_entitlement(
            subscriber,
            CAP_HIGH_CONFIDENCE,
        )

        for snapshot in selected:
            delivery, _ = (
                MagicscoreTelegramDelivery.objects
                .get_or_create(
                    subscriber=subscriber,
                    snapshot=snapshot,
                )
            )

            if delivery.prediction_sent_at is None:
                prediction_rows.append(
                    (
                        delivery,
                        prediction_line(
                            snapshot,
                            lang,
                            show_high_confidence,
                        ),
                    )
                )

        self.stdout.write(
            f"user={subscriber.telegram_user_id} "
            f"plan={plan} "
            f"new predictions={len(prediction_rows)}"
        )

        if dry_run:
            for _, line in prediction_rows:
                self.stdout.write(line)

        elif prediction_rows:
            footer = (
                None
                if is_unlimited
                else TEXTS[lang]["free_footer"]
            )

            chunks = chunk_rows(
                TEXTS[lang]["predictions"],
                prediction_rows,
                footer=footer,
            )

            for message, deliveries in chunks:
                send_message(
                    bot,
                    subscriber.chat_id,
                    message,
                    reply_markup=match_buttons(
                        deliveries,
                        campaign="prediction",
                    ),
                )

                sent_at = timezone.now()

                MagicscoreTelegramDelivery.objects.filter(
                    pk__in=[
                        delivery.pk
                        for delivery in deliveries
                    ],
                    prediction_sent_at__isnull=True,
                ).update(
                    prediction_sent_at=sent_at
                )

        # Results are sent only for predictions that this
        # subscriber actually received.
        result_rows = []

        deliveries = (
            MagicscoreTelegramDelivery.objects
            .filter(
                subscriber=subscriber,
                prediction_sent_at__isnull=False,
                result_sent_at__isnull=True,
                snapshot__model_version=MODEL_VERSION,
                snapshot__settled=True,
                snapshot__settlement_status="SETTLED",
            )
            .select_related(
                "snapshot",
                "snapshot__match",
            )
            .order_by("snapshot_id")
        )

        for delivery in deliveries:
            result_rows.append(
                (
                    delivery,
                    result_line(
                        delivery.snapshot,
                        lang,
                    ),
                )
            )

        self.stdout.write(
            f"user={subscriber.telegram_user_id} "
            f"new results={len(result_rows)}"
        )

        if dry_run:
            for _, line in result_rows:
                self.stdout.write(line)

        elif result_rows:
            chunks = chunk_rows(
                TEXTS[lang]["results"],
                result_rows,
            )

            for message, deliveries in chunks:
                send_message(
                    bot,
                    subscriber.chat_id,
                    message,
                    reply_markup=match_buttons(
                        deliveries,
                        campaign="result",
                    ),
                )

                sent_at = timezone.now()

                MagicscoreTelegramDelivery.objects.filter(
                    pk__in=[
                        delivery.pk
                        for delivery in deliveries
                    ],
                    result_sent_at__isnull=True,
                ).update(
                    result_sent_at=sent_at
                )
