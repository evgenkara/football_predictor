import os

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from data_collector.notifications.telegram import TelegramNotifier, TelegramUnreachableError
from predictions.models import (
    ApiFootballOddsSnapshot,
    MagicscorePredictionSnapshot,
    MagicscoreTelegramDelivery,
    MagicscoreTelegramSubscriber,
    OfficialPick,
)
from predictions.services.official_picks import (
    extract_match_winner_consensus,
)

from predictions.services.official_picks_v2 import (
    SELECTION_VERSION as OFFICIAL_SELECTION_VERSION_V2,
    select_official_picks as select_official_picks_v2,
)

from predictions.services.telegram_access import (
    CAP_HIGH_CONFIDENCE,
    CAP_PREDICTIONS_ALL,
    FREE_DAILY_PREDICTION_LIMIT,
    daily_prediction_limit,
    effective_plan,
    has_entitlement,
)
from predictions.services.telegram_analytics import mark_subscriber_reachable, mark_subscriber_unreachable
from predictions.services.telegram_delivery_policy import TELEGRAM_QUALIFIED_FEED_STARTED_AT
from predictions.services.telegram_selector_observation import (
    observe_selection_safe,
    observe_send_attempt_safe,
    observe_send_failed_safe,
    observe_sent_safe,
)


MODEL_VERSION = "magicscore_1x2_v0.9.1"
MAX_MESSAGE_LENGTH = 3500

TELEGRAM_MIN_CONFIDENCE = 0.60
TELEGRAM_MIN_ODDS = 1.40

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
        "odds": "коефіцієнт",
        "tier": "рівень",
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
        "odds": "коэффициент",
        "tier": "уровень",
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
        "odds": "odds",
        "tier": "tier",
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
    reply_to_message_id=None,
):
    payload = {
        "chat_id": chat_id,
        "text": text,
    }

    if reply_markup:
        payload["reply_markup"] = reply_markup

    if reply_to_message_id is not None:
        payload["reply_parameters"] = {
            "message_id": int(reply_to_message_id),
            # If the original prediction was deleted, still deliver
            # the result instead of losing the notification.
            "allow_sending_without_reply": True,
        }

    return bot._request(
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


def prediction_tier(
    snapshot,
    show_high_confidence=True,
):
    confidence = float(
        snapshot.confidence
    )

    if confidence >= 0.745:
        if show_high_confidence:
            return "HIGH CONFIDENCE"
        return "PREDICTION"

    if confidence >= 0.65:
        return "STRONG"

    return "STANDARD"


def telegram_market(
    snapshot,
    now=None,
):
    """
    Return the latest usable pre-match 1X2 market for a
    Telegram prediction.

    Missing odds do NOT create a delivery. The snapshot is
    therefore reconsidered on future notifier runs after
    Regular/Late Odds collection.
    """
    now = now or timezone.now()

    if (
        str(
            snapshot.snapshot_label
            or ""
        ).upper()
        != "PROSPECTIVE"
    ):
        return None

    if snapshot.kickoff <= now:
        return None

    if (
        float(snapshot.confidence)
        < TELEGRAM_MIN_CONFIDENCE
    ):
        return None

    predicted_outcome = (
        snapshot.predicted_outcome
    )

    if predicted_outcome not in {
        "H",
        "D",
        "A",
    }:
        return None

    odds_snapshots = (
        ApiFootballOddsSnapshot.objects
        .filter(
            match_id=snapshot.match_id,
            available=True,
            captured_at__lte=now,
            captured_at__lt=(
                snapshot.kickoff
            ),
        )
        .order_by(
            "-captured_at",
            "-pk",
        )
    )

    # Use the latest USABLE complete 1X2 observation.
    # If the newest raw snapshot contains no complete Match
    # Winner market, continue to an earlier usable snapshot.
    for odds_snapshot in odds_snapshots:
        consensus = (
            extract_match_winner_consensus(
                odds_snapshot
            )
        )

        if consensus is None:
            continue

        odd = consensus[
            "odds"
        ].get(
            predicted_outcome
        )

        if odd is None:
            continue

        try:
            odd = float(odd)
        except (TypeError, ValueError):
            continue

        # Once the latest usable market is found, its current
        # price decides eligibility. Do not fall back to an
        # older, more favorable price.
        if odd < TELEGRAM_MIN_ODDS:
            return None

        return {
            "odds": odd,
            "odds_snapshot":
                odds_snapshot,
            "bookmaker_count":
                consensus[
                    "bookmaker_count"
                ],
        }

    return None


def prediction_line(
    snapshot,
    lang,
    show_high_confidence,
    market,
):
    text = TEXTS[lang]

    outcome = OUTCOME_LABELS.get(
        snapshot.predicted_outcome,
        snapshot.predicted_outcome,
    )

    hc = (
        "🔥 "
        if (
            show_high_confidence
            and snapshot.high_confidence
        )
        else ""
    )

    tier = prediction_tier(
        snapshot,
        show_high_confidence=(
            show_high_confidence
        ),
    )

    return (
        f"{hc}#{snapshot.id} | "
        f"{kickoff_label(snapshot)}\n"
        f"{snapshot.match}\n"
        f"{text['prediction']}: "
        f"{outcome} | "
        f"{text['probability']}: "
        f"{snapshot.confidence:.1%}\n"
        f"{text['odds']}: "
        f"{market['odds']:.2f} | "
        f"{text['tier']}: {tier}"
    )


def admin_prediction_line(snapshot, lang):
    """
    Full prospective prediction stream for the control/admin channel.

    Admin deliberately receives every prospective model prediction,
    not only product-level Official Picks.
    """
    outcome = OUTCOME_LABELS.get(
        snapshot.predicted_outcome,
        snapshot.predicted_outcome,
    )

    hc = (
        "YES"
        if snapshot.high_confidence
        else "NO"
    )

    return (
        f"🛠 SNAPSHOT #{snapshot.id} | "
        f"{kickoff_label(snapshot)}\n"
        f"{snapshot.match}\n"
        f"prediction: {outcome} | "
        f"confidence: {snapshot.confidence:.1%}\n"
        f"P1: {snapshot.p_home:.1%} | "
        f"X: {snapshot.p_draw:.1%} | "
        f"P2: {snapshot.p_away:.1%}\n"
        f"High Confidence: {hc}\n"
        f"model version: {snapshot.model_version}"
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
        # OFFICIAL PICK V2 AUTO-REEVALUATION
        selector_now = timezone.now()

        selector_result = (
            select_official_picks_v2(
                commit=not options.get(
                    "dry_run",
                    False,
                ),
                now=selector_now,
            )
        )

        self.stdout.write(
            "official-pick-v2 "
            f"scanned={selector_result['scanned']} "
            f"eligible={len(selector_result['eligible'])} "
            f"created={len(selector_result['created'])} "
            f"reasons={selector_result['reasons']}"
        )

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

        prediction_rows = []
        delivery_odds = {}

        # --------------------------------------------------
        # ADMIN CONTROL STREAM
        # --------------------------------------------------
        #
        # Admin receives every new prospective prediction.
        # Official Pick filtering is intentionally NOT used.
        #
        if subscriber.is_admin:

            snapshots = (
                MagicscorePredictionSnapshot.objects
                .filter(
                    model_version=MODEL_VERSION,
                    snapshot_label__iexact="PROSPECTIVE",
                    kickoff__gt=now,
                )
                .select_related(
                    "match",
                    "match__home_team",
                    "match__away_team",
                )
                .order_by(
                    "kickoff",
                    "id",
                )
            )

            if (
                subscriber.start_after_snapshot_id
                is not None
            ):
                snapshots = snapshots.filter(
                    id__gt=(
                        subscriber.start_after_snapshot_id
                    )
                )

            selected_snapshots = [
                snapshot
                for snapshot in snapshots
                if (
                    snapshot.id
                    not in delivered_snapshot_ids
                )
            ]

            for snapshot in selected_snapshots:

                line = admin_prediction_line(
                    snapshot,
                    lang,
                )

                if dry_run:
                    prediction_rows.append(
                        (
                            None,
                            line,
                        )
                    )
                    continue

                delivery, _ = (
                    MagicscoreTelegramDelivery.objects
                    .get_or_create(
                        subscriber=subscriber,
                        snapshot=snapshot,
                    )
                )

                if (
                    delivery.prediction_sent_at
                    is None
                ):
                    prediction_rows.append(
                        (
                            delivery,
                            line,
                        )
                    )

            self.stdout.write(
                f"user={subscriber.telegram_user_id} "
                f"plan={plan} "
                f"new admin predictions="
                f"{len(prediction_rows)}"
            )

        # --------------------------------------------------
        # PRODUCT SUBSCRIBER STREAM
        # --------------------------------------------------
        #
        # Everyone except admin receives qualified prospective
        # predictions:
        #
        #   confidence >= 0.60
        #   median predicted-outcome odds >= 1.40
        #
        # OfficialPick remains a separate product concept.
        #
        else:

            snapshots = (
                MagicscorePredictionSnapshot.objects
                .filter(
                    id__gt=(
                        subscriber.start_after_snapshot_id
                    ),
                    model_version=MODEL_VERSION,
                    snapshot_label__iexact="PROSPECTIVE",
                    kickoff__gt=now,
                    generated_at__lte=now,
                    confidence__gte=(
                        TELEGRAM_MIN_CONFIDENCE
                    ),
                )
                .select_related(
                    "match",
                    "match__home_team",
                    "match__away_team",
                )
                .order_by(
                    "kickoff",
                    "id",
                )
            )

            candidates = [
                snapshot
                for snapshot in snapshots
                if (
                    snapshot.id
                    not in delivered_snapshot_ids
                )
            ]

            # Do not create a delivery for snapshots which
            # currently have no usable odds. They will be
            # reconsidered on the next notifier run.
            eligible = []

            for snapshot in candidates:
                market = telegram_market(
                    snapshot,
                    now=now,
                )

                if market is not None:
                    eligible.append(
                        (
                            snapshot,
                            market,
                        )
                    )

            daily_limit = daily_prediction_limit(
                subscriber,
                now=now,
            )

            if daily_limit is None:
                selected = eligible

            else:
                already_sent = (
                    free_predictions_sent_today(
                        subscriber
                    )
                )

                remaining = max(
                    0,
                    daily_limit - already_sent,
                )

                today = timezone.localdate()

                todays_candidates = [
                    item
                    for item in eligible
                    if timezone.localtime(
                        item[0].kickoff
                    ).date() == today
                ]

                # Limited plans receive the strongest
                # currently eligible predictions first.
                todays_candidates.sort(
                    key=lambda item: (
                        -item[0].confidence,
                        item[0].kickoff,
                        item[0].id,
                    )
                )

                selected = (
                    todays_candidates[:remaining]
                )

                self.stdout.write(
                    f"user={subscriber.telegram_user_id} "
                    f"plan={plan} "
                    f"daily quota="
                    f"{already_sent}/{daily_limit} "
                    f"remaining={remaining}"
                )

            if not dry_run:
                observe_selection_safe(
                    subscriber=subscriber,
                    plan=plan,
                    eligible=eligible,
                    selected=selected,
                    now=now,
                    daily_limit=daily_limit,
                    already_sent=(
                        already_sent
                        if daily_limit is not None
                        else None
                    ),
                    remaining=(
                        remaining
                        if daily_limit is not None
                        else None
                    ),
                )

            show_high_confidence = (
                has_entitlement(
                    subscriber,
                    CAP_HIGH_CONFIDENCE,
                )
            )

            for snapshot, market in selected:

                line = prediction_line(
                    snapshot,
                    lang,
                    show_high_confidence,
                    market,
                )

                if dry_run:
                    prediction_rows.append(
                        (
                            None,
                            line,
                        )
                    )
                    continue

                delivery, _ = (
                    MagicscoreTelegramDelivery.objects
                    .get_or_create(
                        subscriber=subscriber,
                        snapshot=snapshot,
                    )
                )

                if (
                    delivery.prediction_sent_at
                    is None
                ):
                    delivery_odds[delivery.pk] = market["odds"]
                    prediction_rows.append(
                        (
                            delivery,
                            line,
                        )
                    )

            self.stdout.write(
                f"user={subscriber.telegram_user_id} "
                f"plan={plan} "
                f"qualified candidates="
                f"{len(eligible)} "
                f"new predictions="
                f"{len(prediction_rows)}"
            )



        if dry_run:
            for _, line in prediction_rows:
                self.stdout.write(line)

        elif prediction_rows:

            footer = (
                None
                if (
                    subscriber.is_admin
                    or has_entitlement(
                        subscriber,
                        CAP_PREDICTIONS_ALL,
                    )
                )
                else TEXTS[lang]["free_footer"]
            )

            heading = (
                "🛠 MAGICSCORE — ADMIN FEED"
                if subscriber.is_admin
                else TEXTS[lang]["predictions"]
            )

            chunks = chunk_rows(
                heading,
                prediction_rows,
                footer=footer,
            )

            for message, deliveries in chunks:

                if not subscriber.is_admin:
                    observe_send_attempt_safe(
                        deliveries=deliveries,
                        plan=plan,
                        odds_by_delivery=delivery_odds,
                    )

                try:
                    telegram_message = send_message(
                        bot,
                        subscriber.chat_id,
                        message,
                        reply_markup=match_buttons(
                            deliveries,
                            campaign=("admin_prediction" if subscriber.is_admin else "prediction"),
                        ),
                    )
                except TelegramUnreachableError as exc:
                    if not subscriber.is_admin:
                        observe_send_failed_safe(
                            deliveries=deliveries,
                            plan=plan,
                            odds_by_delivery=delivery_odds,
                            failure_class=(
                                type(exc).__name__
                            ),
                        )

                    mark_subscriber_unreachable(subscriber)
                    raise

                except Exception as exc:
                    if not subscriber.is_admin:
                        observe_send_failed_safe(
                            deliveries=deliveries,
                            plan=plan,
                            odds_by_delivery=delivery_odds,
                            failure_class=(
                                type(exc).__name__
                            ),
                        )

                    raise

                message_id = telegram_message.get(
                    "message_id"
                )

                if type(message_id) is not int:
                    if not subscriber.is_admin:
                        observe_send_failed_safe(
                            deliveries=deliveries,
                            plan=plan,
                            odds_by_delivery=delivery_odds,
                            failure_class=(
                                "InvalidTelegramResponse"
                            ),
                        )

                    raise RuntimeError(
                        "Telegram sendMessage returned "
                        "no message_id"
                    )

                sent_at = timezone.now()
                mark_subscriber_reachable(subscriber)

                send_plan = effective_plan(subscriber, now=sent_at)
                access = send_plan
                if send_plan == "plus" and subscriber.plan_expires_at is not None:
                    from predictions.models import MagicscoreTelegramPayment
                    try:
                        if not MagicscoreTelegramPayment.objects.filter(subscriber=subscriber).exists():
                            access = "plus_trial_promo"
                    except Exception:
                        access = None

                for delivery in deliveries:
                    updated = (
                        MagicscoreTelegramDelivery.objects
                        .filter(
                            pk=delivery.pk,
                            prediction_sent_at__isnull=True,
                        )
                        .update(
                            prediction_sent_at=sent_at,
                            prediction_message_id=message_id,
                            plan_at_send=(
                                None
                                if subscriber.is_admin
                                else send_plan
                            ),
                            access_at_send=(
                                None
                                if subscriber.is_admin
                                else access
                            ),
                            predicted_outcome_odds_at_send=(
                                delivery_odds.get(
                                    delivery.pk
                                )
                            ),
                        )
                    )

                    if (
                        updated
                        and not subscriber.is_admin
                    ):
                        observe_sent_safe(
                            delivery=delivery,
                            plan=send_plan,
                            access=access,
                            odds=delivery_odds.get(
                                delivery.pk
                            ),
                            sent_at=sent_at,
                            message_id=message_id,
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
        )

        # Historical compatibility:
        #
        # - legacy Official Picks retain their normal result delivery;
        # - ordinary qualified predictions receive results only when
        #   their prediction was actually sent after rollout of the
        #   new p>=0.60 + odds>=1.40 feed.
        #
        # This prevents old historical Delivery rows from generating
        # a one-time backlog of hundreds of result messages.
        if not subscriber.is_admin:
            deliveries = deliveries.filter(
                Q(
                    prediction_sent_at__gte=(
                        TELEGRAM_QUALIFIED_FEED_STARTED_AT
                    )
                )
                | Q(
                    snapshot__official_picks__selection_version__in=(
                        OfficialPick.SELECTION_VERSION_V1,
                        OFFICIAL_SELECTION_VERSION_V2,
                    )
                )
            )

        deliveries = (
            deliveries
            .distinct()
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
            # Preserve the relationship between a prediction chunk
            # and its results. Predictions that shared one Telegram
            # message also share prediction_message_id.
            grouped_rows = {}

            for delivery, line in result_rows:
                grouped_rows.setdefault(
                    delivery.prediction_message_id,
                    [],
                ).append(
                    (
                        delivery,
                        line,
                    )
                )

            for (
                reply_to_message_id,
                rows,
            ) in grouped_rows.items():
                chunks = chunk_rows(
                    TEXTS[lang]["results"],
                    rows,
                )

                for message, deliveries in chunks:
                    try:
                        result_message = send_message(
                            bot,
                            subscriber.chat_id,
                            message,
                            reply_markup=match_buttons(deliveries, campaign="result"),
                            reply_to_message_id=reply_to_message_id,
                        )
                    except TelegramUnreachableError:
                        mark_subscriber_unreachable(subscriber)
                        raise

                    sent_at = timezone.now()
                    mark_subscriber_reachable(subscriber)
                    result_message_id = result_message.get("message_id") if isinstance(result_message, dict) else None
                    reply = result_message.get("reply_to_message") if isinstance(result_message, dict) else None
                    actual_reply_id = reply.get("message_id") if isinstance(reply, dict) else None

                    MagicscoreTelegramDelivery.objects.filter(
                        pk__in=[
                            delivery.pk
                            for delivery in deliveries
                        ],
                        result_sent_at__isnull=True,
                    ).update(
                        result_sent_at=sent_at,
                        result_message_id=result_message_id if type(result_message_id) is int else None,
                        result_reply_to_message_id=actual_reply_id if type(actual_reply_id) is int else None,
                    )
