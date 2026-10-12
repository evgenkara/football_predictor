import os
from urllib.parse import parse_qsl, urlencode, urlparse, urlsplit, urlunsplit
from datetime import timedelta
import time

import httpx

from django.core.management.base import BaseCommand
from django.utils import timezone
from django.conf import settings

from predictions.models import (
    MagicscorePredictionSnapshot,
    MagicscoreTelegramBotState,
    MagicscoreTelegramInboundMessage,
    MagicscoreTelegramInboundCallback,
    MagicscoreTelegramInboundMessage,
    MagicscoreTelegramSubscriber,
    MagicscoreTelegramSubscription,
)
from predictions.services.telegram_access import effective_plan
from predictions.services.telegram_analytics import (
    parse_start_parameter, split_attribution, record_event,
    mark_subscriber_reachable, mark_subscriber_unreachable,
    is_definitive_unreachable,
)
from predictions.services.telegram_payments import (
    SUBSCRIPTION_PERIOD,
    activate_payment,
    activate_upgrade_payment,
    make_payload,
    make_upgrade_payload,
    parse_payload,
    plan_price,

)


BOT_STATE_NAME = "magicscore_predictions_bot"

TRIAL_DAYS = 30


def news_channel_url():
    value = getattr(settings, "MAGICSCORE_NEWS_CHANNEL_URL", "").strip()
    parsed = urlparse(value)
    if parsed.scheme == "https" and parsed.netloc.lower() in {"t.me", "telegram.me"} and parsed.path.strip("/"):
        return value
    return ""


def news_button():
    url = news_channel_url()
    if url:
        return {"inline_keyboard": [[{"text": "📢 Magicscore News", "url": url}]]}
    return None


def news_to_bot_url():
    """Canonical link for posts in the News channel, when a public bot URL is configured."""
    value = getattr(settings, "MAGICSCORE_BOT_PUBLIC_URL", "").strip()
    parsed = urlsplit(value)
    if parsed.scheme != "https" or parsed.netloc.lower() not in {"t.me", "telegram.me"}:
        return ""
    username = parsed.path.strip("/")
    if not username or "/" in username:
        return ""
    query = [(key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True) if key != "start"]
    query.append(("start", "magicscore_news"))
    return urlunsplit((parsed.scheme, parsed.netloc, "/" + username, urlencode(query), ""))

TRIAL_TEXTS = {
    "uk": (
        "🎁 Вам безкоштовно активовано PLUS на {days} днів "
        "— до {expires}."
    ),
    "ru": (
        "🎁 Вам бесплатно активирован PLUS на {days} дней "
        "— до {expires}."
    ),
    "en": (
        "🎁 PLUS has been activated free for {days} days "
        "— until {expires}."
    ),
}


TEXTS = {
    "uk": {
        "welcome": (
            "⚽ Вітаємо в Magicscore!\n\n"
            "Magicscore аналізує футбольні матчі та надсилає "
            "прогнози до початку гри.\n\n"
            "Ви отримуватимете:\n"
            "• дату та час матчу\n"
            "• команди\n"
            "• прогноз П1 / Х / П2\n"
            "• ймовірність прогнозу\n"
            "• 🔥 позначку прогнозів високої впевненості\n"
            "• фактичний рахунок після завершення матчу\n"
            "• ✅ правильний або ❌ неправильний прогноз\n\n"
            "Система зараз проходить проспективне тестування: "
            "кожен прогноз фіксується до початку матчу.\n\n"
            "/status — стан підписки\n"
            "/help — можливості бота\n"
            "/stop — зупинити повідомлення"
        ),
        "help": (
            "⚽ Magicscore Predictions\n\n"
            "Бот надсилає футбольні прогнози до початку матчів "
            "та повідомляє фактичний результат після завершення.\n\n"
            "/status — стан підписки\n"
            "/stop — відписатися\n"
            "/start — підписатися знову"
        ),
        "active": "✅ Підписка Magicscore активна.",
        "inactive": "⏸ Підписка Magicscore неактивна. Натисніть /start для відновлення.",
        "stopped": "⏸ Повідомлення Magicscore вимкнено.\n\nЩоб підписатися знову: /start",
        "plans": (
            "💎 ТАРИФИ MAGICSCORE\n\n"
            "🆓 FREE\n"
            "• обмежена кількість прогнозів 1X2\n"
            "• ймовірність прогнозу\n"
            "• результати прогнозів\n"
            "• посилання на сторінку матчу\n\n"
            "⭐ PLUS — €4.99 / місяць\n"
            "• усі прогнози 1X2\n"
            "• усі 🔥 High Confidence прогнози\n"
            "• миттєві повідомлення\n"
            "• розширена сторінка матчу\n\n"
            "💎 PRO — €9.99 / місяць\n"
            "• усе з PLUS\n"
            "• Over / Under 2.5\n"
            "• BTTS\n"
            "• ринкові коефіцієнти\n"
            "• Market Edge\n"
            "• Value Signals\n"
            "• повна аналітика матчу\n\n"
            "Оплату підключимо найближчим етапом."
        ),
        "myplan": "Ваш тариф: {plan}",
    },

    "ru": {
        "welcome": (
            "⚽ Добро пожаловать в Magicscore!\n\n"
            "Magicscore анализирует футбольные матчи и отправляет "
            "прогнозы до начала игры.\n\n"
            "Вы будете получать:\n"
            "• дату и время матча\n"
            "• команды\n"
            "• прогноз П1 / Х / П2\n"
            "• вероятность прогноза\n"
            "• 🔥 отметку прогнозов высокой уверенности\n"
            "• итоговый счёт после завершения матча\n"
            "• ✅ правильный или ❌ неправильный прогноз\n\n"
            "Система сейчас проходит проспективное тестирование: "
            "каждый прогноз фиксируется до начала матча.\n\n"
            "/status — состояние подписки\n"
            "/help — возможности бота\n"
            "/stop — остановить уведомления"
        ),
        "help": (
            "⚽ Magicscore Predictions\n\n"
            "Бот отправляет футбольные прогнозы до начала матчей "
            "и сообщает фактический результат после завершения.\n\n"
            "/status — состояние подписки\n"
            "/stop — отписаться\n"
            "/start — подписаться снова"
        ),
        "active": "✅ Подписка Magicscore активна.",
        "inactive": "⏸ Подписка Magicscore неактивна. Нажмите /start для восстановления.",
        "stopped": "⏸ Уведомления Magicscore отключены.\n\nЧтобы подписаться снова: /start",
        "plans": (
            "💎 ТАРИФЫ MAGICSCORE\n\n"
            "🆓 FREE\n"
            "• ограниченное количество прогнозов 1X2\n"
            "• вероятность прогноза\n"
            "• результаты прогнозов\n"
            "• ссылка на страницу матча\n\n"
            "⭐ PLUS — €4.99 / месяц\n"
            "• все прогнозы 1X2\n"
            "• все 🔥 High Confidence прогнозы\n"
            "• мгновенные уведомления\n"
            "• расширенная страница матча\n\n"
            "💎 PRO — €9.99 / месяц\n"
            "• всё из PLUS\n"
            "• Over / Under 2.5\n"
            "• BTTS\n"
            "• рыночные коэффициенты\n"
            "• Market Edge\n"
            "• Value Signals\n"
            "• полная аналитика матча\n\n"
            "Оплату подключим на следующем этапе."
        ),
        "myplan": "Ваш тариф: {plan}",
    },

    "en": {
        "welcome": (
            "⚽ Welcome to Magicscore!\n\n"
            "Magicscore analyzes football matches and sends "
            "predictions before kickoff.\n\n"
            "You will receive:\n"
            "• match date and time\n"
            "• teams\n"
            "• 1 / X / 2 prediction\n"
            "• prediction probability\n"
            "• 🔥 high-confidence alerts\n"
            "• final score after the match\n"
            "• ✅ correct or ❌ incorrect prediction result\n\n"
            "The system is currently undergoing prospective validation: "
            "every prediction is recorded before kickoff.\n\n"
            "/status — subscription status\n"
            "/help — bot features\n"
            "/stop — stop notifications"
        ),
        "help": (
            "⚽ Magicscore Predictions\n\n"
            "The bot sends football predictions before kickoff "
            "and reports the final result after the match.\n\n"
            "/status — subscription status\n"
            "/stop — unsubscribe\n"
            "/start — subscribe again"
        ),
        "active": "✅ Your Magicscore subscription is active.",
        "inactive": "⏸ Your Magicscore subscription is inactive. Use /start to subscribe again.",
        "stopped": "⏸ Magicscore notifications have been disabled.\n\nUse /start to subscribe again.",
        "plans": (
            "💎 MAGICSCORE PLANS\n\n"
            "🆓 FREE\n"
            "• limited 1X2 predictions\n"
            "• prediction probabilities\n"
            "• prediction results\n"
            "• match page link\n\n"
            "⭐ PLUS — €4.99 / month\n"
            "• all 1X2 predictions\n"
            "• all 🔥 High Confidence predictions\n"
            "• instant notifications\n"
            "• extended match page\n\n"
            "💎 PRO — €9.99 / month\n"
            "• everything in PLUS\n"
            "• Over / Under 2.5\n"
            "• BTTS\n"
            "• market odds\n"
            "• Market Edge\n"
            "• Value Signals\n"
            "• full match analytics\n\n"
            "Payments will be enabled in the next stage."
        ),
        "myplan": "Your plan: {plan}",
    },
}


def render_myplan(subscriber, language):
    now = timezone.now()

    if subscriber is None:
        if language == "uk":
            return (
                "🆓 Ваш тариф: FREE\n\n"
                "/upgrade — переглянути PLUS та PRO"
            )
        if language == "ru":
            return (
                "🆓 Ваш тариф: FREE\n\n"
                "/upgrade — посмотреть PLUS и PRO"
            )
        return (
            "🆓 Your plan: FREE\n\n"
            "/upgrade — view PLUS and PRO"
        )

    plan = effective_plan(subscriber)
    stored_plan = subscriber.plan
    expires = subscriber.plan_expires_at

    # Expired PLUS/PRO is effectively FREE.
    if plan == "free":
        if (
            stored_plan in {"plus", "pro"}
            and expires is not None
            and expires <= now
        ):
            expired_date = timezone.localtime(
                expires
            ).strftime("%d.%m.%Y")

            if language == "uk":
                return (
                    "🆓 Ваш тариф: FREE\n\n"
                    f"Попередній {stored_plan.upper()} завершився "
                    f"{expired_date}.\n"
                    "/upgrade — поновити доступ"
                )

            if language == "ru":
                return (
                    "🆓 Ваш тариф: FREE\n\n"
                    f"Предыдущий {stored_plan.upper()} закончился "
                    f"{expired_date}.\n"
                    "/upgrade — продлить доступ"
                )

            return (
                "🆓 Your plan: FREE\n\n"
                f"Your previous {stored_plan.upper()} access ended "
                f"on {expired_date}.\n"
                "/upgrade — renew access"
            )

        if language == "uk":
            return (
                "🆓 Ваш тариф: FREE\n\n"
                "/upgrade — перейти на PLUS або PRO"
            )
        if language == "ru":
            return (
                "🆓 Ваш тариф: FREE\n\n"
                "/upgrade — перейти на PLUS или PRO"
            )
        return (
            "🆓 Your plan: FREE\n\n"
            "/upgrade — switch to PLUS or PRO"
        )

    # Non-expiring manually granted access.
    if expires is None:
        if language == "uk":
            return (
                f"💎 Ваш тариф: {plan.upper()}\n"
                "♾ Безстроковий доступ"
            )
        if language == "ru":
            return (
                f"💎 Ваш тариф: {plan.upper()}\n"
                "♾ Бессрочный доступ"
            )
        return (
            f"💎 Your plan: {plan.upper()}\n"
            "♾ Unlimited access"
        )

    expires_local = timezone.localtime(expires)
    expires_text = expires_local.strftime("%d.%m.%Y")

    seconds_left = max(
        0,
        (expires - now).total_seconds(),
    )
    days_left = max(
        1,
        int((seconds_left + 86399) // 86400),
    )

    # If a Telegram Stars subscription exists, this is paid access.
    has_stars_subscription = (
        MagicscoreTelegramSubscription.objects
        .filter(subscriber=subscriber)
        .exists()
    )

    if has_stars_subscription:
        if language == "uk":
            return (
                f"💎 Ваш тариф: {plan.upper()}\n"
                "⭐ Telegram Stars підписка\n"
                f"Поточний період до: {expires_text}\n"
                f"Залишилось: {days_left} дн."
            )

        if language == "ru":
            return (
                f"💎 Ваш тариф: {plan.upper()}\n"
                "⭐ Подписка Telegram Stars\n"
                f"Текущий период до: {expires_text}\n"
                f"Осталось: {days_left} дн."
            )

        return (
            f"💎 Your plan: {plan.upper()}\n"
            "⭐ Telegram Stars subscription\n"
            f"Current period until: {expires_text}\n"
            f"Remaining: {days_left} days"
        )

    # Finite access without a payment record = trial/promo/manual grant.
    if language == "uk":
        return (
            f"⭐ Ваш тариф: {plan.upper()}\n"
            "🎁 Безкоштовний період\n"
            f"Діє до: {expires_text}\n"
            f"Залишилось: {days_left} дн.\n\n"
            "Після завершення: FREE"
        )

    if language == "ru":
        return (
            f"⭐ Ваш тариф: {plan.upper()}\n"
            "🎁 Бесплатный период\n"
            f"Действует до: {expires_text}\n"
            f"Осталось: {days_left} дн.\n\n"
            "После окончания: FREE"
        )

    return (
        f"⭐ Your plan: {plan.upper()}\n"
        "🎁 Free trial\n"
        f"Valid until: {expires_text}\n"
        f"Remaining: {days_left} days\n\n"
        "After trial: FREE"
    )


def normalize_language(value):
    code = (value or "en").lower().replace("_", "-").split("-")[0]

    if code in ("uk", "ru"):
        return code

    return "en"


class TelegramAPI:
    def __init__(self, token):
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.client = httpx.Client(timeout=35.0)

    def close(self):
        self.client.close()

    def call(self, method, payload=None):
        response = self.client.post(
            f"{self.base_url}/{method}",
            json=payload or {},
        )

        try:
            data = response.json()
        except ValueError:
            raise RuntimeError(
                f"Telegram API {method} failed: "
                f"HTTP {response.status_code}"
            )

        if not response.is_success or not data.get("ok"):
            raise RuntimeError(
                f"Telegram API {method} failed: "
                f"{data.get('error_code', response.status_code)} "
                f"{data.get('description', 'unknown error')}"
            )

        return data.get("result")

    def send(self, chat_id, text, reply_markup=None):
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        try:
            subscriber = MagicscoreTelegramSubscriber.objects.filter(chat_id=chat_id).first()
        except Exception:
            subscriber = None
        try:
            result = self.call("sendMessage", payload)
        except Exception as exc:
            if is_definitive_unreachable(exc):
                mark_subscriber_unreachable(subscriber)
            raise
        mark_subscriber_reachable(subscriber)
        return result


class Command(BaseCommand):
    help = "Run the multi-user Magicscore predictions Telegram bot."

    def handle(self, *args, **options):
        token = os.getenv(
            "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN"
        )

        if not token:
            raise SystemExit(
                "MAGICSCORE_PREDICTIONS_TELEGRAM_BOT_TOKEN "
                "is not configured"
            )

        state, _ = MagicscoreTelegramBotState.objects.get_or_create(
            name=BOT_STATE_NAME
        )

        api = TelegramAPI(token)

        self.stdout.write(
            self.style.SUCCESS(
                "Magicscore predictions Telegram listener started"
            )
        )

        try:
            while True:
                try:
                    updates = api.call(
                        "getUpdates",
                        {
                            "offset": state.last_update_id + 1,
                            "timeout": 25,
                            "allowed_updates": [
                                "message",
                                "callback_query",
                                "pre_checkout_query",
                                "subscription",
                                "my_chat_member",
                            ],
                        },
                    ) or []

                    for update in updates:
                        update_id = int(update["update_id"])

                        try:
                            self.handle_update(api, update)
                        except Exception as exc:
                            self.stderr.write(
                                f"Update {update_id} failed: {exc}"
                            )

                        # Never let one malformed update block the queue.
                        state.last_update_id = update_id
                        state.save(
                            update_fields=[
                                "last_update_id",
                                "updated_at",
                            ]
                        )

                except httpx.HTTPError as exc:
                    self.stderr.write(
                        f"Telegram network error: {exc}"
                    )
                    time.sleep(5)

                except Exception as exc:
                    self.stderr.write(
                        f"Telegram listener error: {exc}"
                    )
                    time.sleep(5)

        except KeyboardInterrupt:
            self.stdout.write("Stopping listener")

        finally:
            api.close()

    def handle_update(self, api, update):
        if update.get("my_chat_member"):
            self.handle_membership_update(update["my_chat_member"])
            return
        if update.get("pre_checkout_query"):
            self.handle_pre_checkout(
                api,
                update["pre_checkout_query"],
            )
            return

        if update.get("callback_query"):
            self.handle_callback_query(
                api,
                update["callback_query"],
            )
            return

        if update.get("subscription"):
            self.handle_subscription_update(
                update["subscription"]
            )
            return
        message = update.get("message") or {}

        if message.get("successful_payment"):
            sender = message.get("from") or {}
            mark_subscriber_reachable(MagicscoreTelegramSubscriber.objects.filter(
                telegram_user_id=sender.get("id"),
            ).first())
            self.handle_successful_payment(
                api,
                message,
            )
            return

        if not message:
            return

        chat = message.get("chat") or {}
        sender = message.get("from") or {}

        # For now Magicscore subscriptions are private-chat only.
        if chat.get("type") != "private":
            return

        chat_id = chat.get("id")
        user_id = sender.get("id")

        if chat_id is None or user_id is None:
            return

        message_id = message.get("message_id")

        if message_id is not None:
            inbound, created = (
                MagicscoreTelegramInboundMessage.objects
                .get_or_create(
                    bot_name=BOT_STATE_NAME,
                    chat_id=chat_id,
                    message_id=message_id,
                    defaults={
                        "update_id": update.get("update_id"),
                    },
                )
            )

            if not created:
                self.stdout.write(
                    f"DUPLICATE ignored "
                    f"update_id={update.get('update_id')} "
                    f"chat_id={chat_id} "
                    f"message_id={message_id}"
                )
                return

        language = normalize_language(
            sender.get("language_code")
        )

        text = (message.get("text") or "").strip()
        command = text.split()[0].lower() if text else ""

        # Telegram may send /start@botname.
        command = command.split("@")[0]


        subscriber = (
            MagicscoreTelegramSubscriber.objects
            .filter(telegram_user_id=user_id)
            .first()
        )
        mark_subscriber_reachable(subscriber)

        if command == "/start":
            start_source, start_campaign = split_attribution(parse_start_parameter(text))
            current_max = (
                MagicscorePredictionSnapshot.objects
                .order_by("-id")
                .values_list("id", flat=True)
                .first()
                or 0
            )

            trial_granted = False

            if subscriber is None:
                trial_expires_at = (
                    timezone.now()
                    + timedelta(days=TRIAL_DAYS)
                )

                subscriber = MagicscoreTelegramSubscriber.objects.create(
                    telegram_user_id=user_id,
                    chat_id=chat_id,
                    username=sender.get("username") or "",
                    first_name=sender.get("first_name") or "",
                    language_code=language,
                    is_active=True,
                    is_reachable=True,
                    is_admin=False,
                    plan=MagicscoreTelegramSubscriber.Plan.PLUS,
                    plan_expires_at=trial_expires_at,
                    start_after_snapshot_id=current_max,
                    acquisition_source=start_source,
                    acquisition_campaign=start_campaign,
                )

                trial_granted = True

            else:
                was_inactive = not subscriber.is_active

                subscriber.chat_id = chat_id
                subscriber.username = sender.get("username") or ""
                subscriber.first_name = sender.get("first_name") or ""
                subscriber.language_code = language
                subscriber.is_active = True

                # Do not send backlog accumulated while unsubscribed.
                if was_inactive:
                    subscriber.start_after_snapshot_id = current_max

                subscriber.save()


            record_event(subscriber, "bot_started", source=start_source, campaign=start_campaign)
            if trial_granted:
                record_event(subscriber, "trial_started", source=start_source, campaign=start_campaign)

            welcome_text = TEXTS[language]["welcome"]

            if trial_granted:
                expires = timezone.localtime(
                    subscriber.plan_expires_at
                ).strftime("%d.%m.%Y")

                welcome_text += (
                    "\n\n"
                    + TRIAL_TEXTS[language].format(
                        days=TRIAL_DAYS,
                        expires=expires,
                    )
                )

            if news_button():
                api.send(chat_id, welcome_text, reply_markup=news_button())
            else:
                api.send(chat_id, welcome_text)

            self.stdout.write(
                f"Subscribed user={user_id} "
                f"lang={language} "
                f"after_snapshot={subscriber.start_after_snapshot_id}"
            )
            return

        # Update language/profile whenever an existing subscriber talks to us.
        if subscriber is not None:
            subscriber.chat_id = chat_id
            subscriber.username = sender.get("username") or ""
            subscriber.first_name = sender.get("first_name") or ""
            subscriber.language_code = language
            subscriber.save()

        if command == "/stop":
            if subscriber is not None:
                subscriber.is_active = False
                subscriber.save(
                    update_fields=[
                        "is_active",
                        "last_seen_at",
                    ]
                )

            api.send(
                chat_id,
                TEXTS[language]["stopped"],
            )
            return

        if command == "/status":
            active = bool(
                subscriber is not None
                and subscriber.is_active
            )

            api.send(
                chat_id,
                TEXTS[language][
                    "active" if active else "inactive"
                ],
            )
            return

        if command == "/plans":
            api.send(
                chat_id,
                TEXTS[language]["plans"],
            )
            return

        if command == "/myplan":
            api.send(
                chat_id,
                render_myplan(
                    subscriber,
                    language,
                ),
            )
            return
        if command == "/upgrade":
            record_event(subscriber, "upgrade_opened")
            self.send_upgrade(api, subscriber, chat_id, language)
            return

        if command == "/cancel":
            self.cancel_subscription(
                api,
                subscriber,
                chat_id,
                language,
            )
            return

        if command == "/paysupport":
            contact = os.getenv(
                "MAGICSCORE_PAYMENT_SUPPORT_CONTACT",
                "support@magicscore.pro",
            )
            api.send(
                chat_id,
                f"💳 Magicscore payment support:\n{contact}",
            )
            return
        if command == "/help":
            if news_button():
                api.send(chat_id, TEXTS[language]["help"], reply_markup=news_button())
            else:
                api.send(chat_id, TEXTS[language]["help"])
            return

        if news_button():
            api.send(chat_id, TEXTS[language]["help"], reply_markup=news_button())
        else:
            api.send(chat_id, TEXTS[language]["help"])

    def handle_membership_update(self, update):
        if (update.get("chat") or {}).get("type") != "private":
            return
        user_id = (update.get("chat") or {}).get("id")
        subscriber = MagicscoreTelegramSubscriber.objects.filter(telegram_user_id=user_id).first()
        if subscriber is None:
            return
        old = (update.get("old_chat_member") or {}).get("status")
        new = (update.get("new_chat_member") or {}).get("status")
        if new == "kicked" and old != "kicked":
            mark_subscriber_unreachable(subscriber)
        elif old == "kicked" and new in {"member", "administrator"}:
            mark_subscriber_reachable(subscriber)
    def send_upgrade(
        self,
        api,
        subscriber,
        chat_id,
        language,
    ):
        if subscriber is None:
            api.send(chat_id, "Use /start first.")
            return

        current = effective_plan(subscriber)

        if current == "pro":
            messages = {
                "uk": (
                    "💎 У вас уже активний максимальний "
                    "тариф PRO."
                ),
                "ru": (
                    "💎 У вас уже активен максимальный "
                    "тариф PRO."
                ),
                "en": (
                    "💎 You already have the highest "
                    "Magicscore plan: PRO."
                ),
            }

            api.send(
                chat_id,
                messages[language],
            )
            return

        # Non-expiring internal PLUS access should not be converted
        # into a commercial subscription automatically.
        if (
            current == "plus"
            and subscriber.plan_expires_at is None
        ):
            api.send(
                chat_id,
                "✅ PLUS Internal/Beta access.",
            )
            return

        plus_price = plan_price("plus")
        pro_price = plan_price("pro")

        # PLUS users are never offered PLUS again.
        # The PLUS -> PRO upgrade costs the PLUS price and is a
        # one-time payment covering the remainder of the current
        # PLUS period.
        if current == "plus":
            if plus_price <= 0 or plus_price > 10000:
                api.send(
                    chat_id,
                    "PRO upgrade price is not configured.",
                )
                return

            expires = timezone.localtime(
                subscriber.plan_expires_at
            ).strftime("%d.%m.%Y")

            texts = {
                "uk": (
                    "💎 Перехід PLUS → PRO\n\n"
                    f"Вартість переходу: {plus_price} ⭐\n"
                    f"PRO буде активний до {expires}.\n\n"
                    "Якщо PLUS оплачений через Telegram Stars, "
                    "його автопродовження буде вимкнено перед "
                    "створенням рахунку, тому подвійного "
                    "автосписання не буде.\n\n"
                    "Після завершення поточного періоду PRO "
                    "можна буде оформити за звичайною ціною."
                ),
                "ru": (
                    "💎 Переход PLUS → PRO\n\n"
                    f"Стоимость перехода: {plus_price} ⭐\n"
                    f"PRO будет активен до {expires}.\n\n"
                    "Если PLUS оплачен через Telegram Stars, "
                    "его автопродление будет отключено перед "
                    "созданием счёта, поэтому двойного "
                    "автосписания не будет.\n\n"
                    "После окончания текущего периода PRO "
                    "можно будет оформить по обычной цене."
                ),
                "en": (
                    "💎 PLUS → PRO upgrade\n\n"
                    f"Upgrade price: {plus_price} ⭐\n"
                    f"PRO will be active until {expires}.\n\n"
                    "If PLUS is a paid Telegram Stars "
                    "subscription, its automatic renewal will "
                    "be disabled before the upgrade invoice is "
                    "created, preventing double renewal.\n\n"
                    "After the current period ends, PRO can be "
                    "subscribed to at its regular price."
                ),
            }

            api.call(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": texts[language],
                    "reply_markup": {
                        "inline_keyboard": [
                            [
                                {
                                    "text": (
                                        "💎 PRO — "
                                        f"{plus_price} ⭐"
                                    ),
                                    "callback_data": (
                                        "upgrade:pro"
                                    ),
                                }
                            ],
                        ]
                    },
                },
            )
            return

        # FREE users may choose either recurring subscription.
        api.call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    "⭐ Choose your Magicscore subscription\n\n"
                    f"PLUS — {plus_price} ⭐ / 30 days\n"
                    f"PRO — {pro_price} ⭐ / 30 days"
                ),
                "reply_markup": {
                    "inline_keyboard": [
                        [
                            {
                                "text": (
                                    f"⭐ PLUS — {plus_price}"
                                ),
                                "callback_data": "buy:plus",
                            }
                        ],
                        [
                            {
                                "text": (
                                    f"💎 PRO — {pro_price}"
                                ),
                                "callback_data": "buy:pro",
                            }
                        ],
                    ]
                },
            },
        )

    def handle_callback_query(self, api, query):
        query_id = query["id"]
        sender = query.get("from") or {}
        user_id = sender.get("id")

        data = query.get("data") or ""

        _, first_seen = (
            MagicscoreTelegramInboundCallback.objects
            .get_or_create(
                bot_name=BOT_STATE_NAME,
                callback_query_id=query_id,
                defaults={
                    "telegram_user_id": user_id,
                    "callback_data": data,
                },
            )
        )

        if not first_seen:
            self.stdout.write(
                f"DUPLICATE_CALLBACK ignored "
                f"query_id={query_id} "
                f"user={user_id} "
                f"data={data}"
            )
            return

        mark_subscriber_reachable(MagicscoreTelegramSubscriber.objects.filter(
            telegram_user_id=user_id,
        ).first())

        is_upgrade = data == "upgrade:pro"
        is_purchase = data.startswith("buy:")

        if not is_upgrade and not is_purchase:
            api.call(
                "answerCallbackQuery",
                {"callback_query_id": query_id},
            )
            return

        plan = (
            "pro"
            if is_upgrade
            else data.split(":", 1)[1]
        )

        if plan not in {"plus", "pro"}:
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": "Invalid plan.",
                    "show_alert": True,
                },
            )
            return

        subscriber = (
            MagicscoreTelegramSubscriber.objects
            .filter(
                telegram_user_id=user_id,
                is_active=True,
            )
            .first()
        )

        if subscriber is None:
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": "Use /start first.",
                    "show_alert": True,
                },
            )
            return

        current = effective_plan(subscriber)

        if is_upgrade:
            if (
                current != "plus"
                or subscriber.plan_expires_at is None
                or subscriber.plan_expires_at
                <= timezone.now()
            ):
                api.call(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": query_id,
                        "text": (
                            "PLUS must be active to upgrade "
                            "to PRO."
                        ),
                        "show_alert": True,
                    },
                )
                return

            amount = plan_price("plus")

            if amount <= 0 or amount > 10000:
                api.call(
                    "answerCallbackQuery",
                    {
                        "callback_query_id": query_id,
                        "text": (
                            "Upgrade price is not configured."
                        ),
                        "show_alert": True,
                    },
                )
                return

            # If PLUS is a real recurring Stars subscription,
            # disable its next renewal BEFORE selling the one-time
            # upgrade. Current PLUS access remains valid through
            # current_period_end.
            paid_subscription = (
                MagicscoreTelegramSubscription.objects
                .filter(
                    subscriber=subscriber,
                    plan=(
                        MagicscoreTelegramSubscriber
                        .Plan.PLUS
                    ),
                    status=(
                        MagicscoreTelegramSubscription
                        .Status.ACTIVE
                    ),
                    auto_renew=True,
                )
                .first()
            )

            canceled_subscription = None

            if paid_subscription is not None:
                if not paid_subscription.initial_charge_id:
                    api.call(
                        "answerCallbackQuery",
                        {
                            "callback_query_id": query_id,
                            "text": (
                                "PLUS payment identifier is "
                                "missing. Upgrade stopped to "
                                "prevent double renewal."
                            ),
                            "show_alert": True,
                        },
                    )
                    return

                try:
                    api.call(
                        "editUserStarSubscription",
                        {
                            "user_id": (
                                subscriber.telegram_user_id
                            ),
                            "telegram_payment_charge_id": (
                                paid_subscription
                                .initial_charge_id
                            ),
                            "is_canceled": True,
                        },
                    )
                except Exception as exc:
                    self.stderr.write(
                        "PLUS auto-renew cancellation "
                        f"failed user={user_id}: {exc}"
                    )

                    api.call(
                        "answerCallbackQuery",
                        {
                            "callback_query_id": query_id,
                            "text": (
                                "Could not safely disable PLUS "
                                "renewal. Upgrade was not "
                                "created."
                            ),
                            "show_alert": True,
                        },
                    )
                    return

                paid_subscription.status = (
                    MagicscoreTelegramSubscription
                    .Status.CANCELED
                )
                paid_subscription.auto_renew = False
                paid_subscription.save(
                    update_fields=[
                        "status",
                        "auto_renew",
                        "updated_at",
                    ]
                )

                canceled_subscription = paid_subscription

            payload = make_upgrade_payload(
                subscriber,
                amount,
            )

            try:
                # No subscription_period:
                # this is deliberately a ONE-TIME Stars payment.
                invoice_url = api.call(
                    "createInvoiceLink",
                    {
                        "title": (
                            "Magicscore PRO Upgrade"
                        ),
                        "description": (
                            "One-time PLUS to PRO upgrade "
                            "for the current access period."
                        ),
                        "payload": payload,
                        "currency": "XTR",
                        "prices": [
                            {
                                "label": (
                                    "PLUS to PRO upgrade"
                                ),
                                "amount": amount,
                            }
                        ],
                    },
                )
            except Exception:
                # Invoice creation failed after PLUS renewal was
                # disabled. Restore it so the user is not harmed.
                if (
                    canceled_subscription is not None
                    and canceled_subscription.initial_charge_id
                ):
                    try:
                        api.call(
                            "editUserStarSubscription",
                            {
                                "user_id": (
                                    subscriber.telegram_user_id
                                ),
                                "telegram_payment_charge_id": (
                                    canceled_subscription
                                    .initial_charge_id
                                ),
                                "is_canceled": False,
                            },
                        )

                        canceled_subscription.status = (
                            MagicscoreTelegramSubscription
                            .Status.ACTIVE
                        )
                        canceled_subscription.auto_renew = True
                        canceled_subscription.save(
                            update_fields=[
                                "status",
                                "auto_renew",
                                "updated_at",
                            ]
                        )
                    except Exception as restore_exc:
                        self.stderr.write(
                            "PLUS renewal restore failed "
                            f"user={user_id}: {restore_exc}"
                        )

                raise

            api.call(
                "answerCallbackQuery",
                {"callback_query_id": query_id},
            )

            expires = timezone.localtime(
                subscriber.plan_expires_at
            ).strftime("%d.%m.%Y")

            api.call(
                "sendMessage",
                {
                    "chat_id": subscriber.chat_id,
                    "text": (
                        "💎 Magicscore PLUS → PRO\n\n"
                        f"Upgrade: {amount} Stars\n"
                        f"PRO access until {expires}\n\n"
                        "This is a one-time upgrade payment."
                    ),
                    "reply_markup": {
                        "inline_keyboard": [
                            [
                                {
                                    "text": (
                                        f"💎 Upgrade for "
                                        f"{amount} Stars"
                                    ),
                                    "url": invoice_url,
                                }
                            ]
                        ]
                    },
                },
            )
            return

        # Normal recurring purchase is only available from FREE.
        if current in {"plus", "pro"}:
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": (
                        "Use /upgrade for your current plan."
                    ),
                    "show_alert": True,
                },
            )
            return

        active_paid = (
            MagicscoreTelegramSubscription.objects
            .filter(
                subscriber=subscriber,
                status=(
                    MagicscoreTelegramSubscription
                    .Status.ACTIVE
                ),
                auto_renew=True,
            )
            .first()
        )

        if active_paid is not None:
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": (
                        "An active paid subscription already "
                        "exists."
                    ),
                    "show_alert": True,
                },
            )
            return

        amount = plan_price(plan)

        if amount <= 0 or amount > 10000:
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": "Plan price is not configured.",
                    "show_alert": True,
                },
            )
            return

        payload = make_payload(
            subscriber,
            plan,
            amount,
        )

        api.call(
            "answerCallbackQuery",
            {"callback_query_id": query_id},
        )

        title = (
            "Magicscore Plus"
            if plan == "plus"
            else "Magicscore Pro"
        )

        invoice_url = api.call(
            "createInvoiceLink",
            {
                "title": title,
                "description": (
                    f"{title} subscription for 30 days. "
                    "Automatically renews every 30 days."
                ),
                "payload": payload,
                "currency": "XTR",
                "prices": [
                    {
                        "label": title,
                        "amount": amount,
                    }
                ],
                "subscription_period": SUBSCRIPTION_PERIOD,
            },
        )

        api.call(
            "sendMessage",
            {
                "chat_id": subscriber.chat_id,
                "text": (
                    f"⭐ {title}\n\n"
                    f"{amount} Stars / 30 days\n"
                    "Automatic renewal every 30 days."
                ),
                "reply_markup": {
                    "inline_keyboard": [
                        [
                            {
                                "text": (
                                    f"⭐ Pay {amount} Stars"
                                ),
                                "url": invoice_url,
                            }
                        ]
                    ]
                },
            },
        )

    def handle_pre_checkout(self, api, query):
        payload = parse_payload(
            query.get("invoice_payload")
        )

        ok = True
        error = None

        if payload is None:
            ok = False
            error = "Invalid Magicscore invoice."

        subscriber = None

        if ok:
            subscriber = (
                MagicscoreTelegramSubscriber.objects
                .filter(pk=payload["subscriber_id"])
                .first()
            )

            if (
                subscriber is None
                or subscriber.telegram_user_id
                != query["from"]["id"]
            ):
                ok = False
                error = (
                    "This invoice belongs to another user. "
                    "Open /upgrade in your own Magicscore chat."
                )

        if ok and query.get("currency") != "XTR":
            ok = False
            error = "Invalid payment currency."

        if (
            ok
            and int(query.get("total_amount", 0))
            != payload["amount"]
        ):
            ok = False
            error = "Invalid payment amount."

        if (
            ok
            and payload["kind"] == "upgrade"
            and (
                effective_plan(subscriber) != "plus"
                or subscriber.plan_expires_at is None
                or subscriber.plan_expires_at
                <= timezone.now()
            )
        ):
            ok = False
            error = (
                "PLUS access is no longer active. "
                "Open /upgrade again."
            )

        if (
            ok
            and payload["kind"] == "subscription"
            and effective_plan(subscriber)
            in {"plus", "pro"}
        ):
            ok = False
            error = (
                "Your current plan changed. "
                "Open /upgrade again."
            )

        body = {
            "pre_checkout_query_id": query["id"],
            "ok": ok,
        }

        if not ok:
            body["error_message"] = error

        api.call(
            "answerPreCheckoutQuery",
            body,
        )

    def handle_successful_payment(self, api, message):
        payment = message["successful_payment"]
        sender = message.get("from") or {}

        subscriber = (
            MagicscoreTelegramSubscriber.objects
            .filter(
                telegram_user_id=sender.get("id")
            )
            .first()
        )

        if subscriber is None:
            raise RuntimeError(
                "Successful payment from unknown subscriber"
            )

        parsed = parse_payload(
            payment.get("invoice_payload")
        )

        if parsed is None:
            raise RuntimeError(
                "Successful payment has invalid payload"
            )

        if parsed["kind"] == "upgrade":
            plan, expiration = activate_upgrade_payment(
                subscriber,
                payment,
            )
            record_event(subscriber, "subscription_started", metadata={"plan": plan, "kind": "upgrade"})

            end_text = timezone.localtime(
                expiration
            ).strftime("%d.%m.%Y %H:%M")

            api.send(
                subscriber.chat_id,
                (
                    "✅ Upgrade successful!\n\n"
                    "Magicscore PRO activated.\n"
                    f"PRO access: until {end_text}\n\n"
                    "The PLUS recurring renewal is not "
                    "carried over to PRO. When this period "
                    "ends, /upgrade will offer the regular "
                    "PRO subscription."
                ),
            )

            self.stdout.write(
                "PRO upgrade activated "
                f"user={subscriber.telegram_user_id}"
            )
            return

        plan, expiration = activate_payment(
            subscriber,
            payment,
        )
        record_event(subscriber, "subscription_started", metadata={"plan": plan})

        end_text = (
            timezone.localtime(expiration).strftime(
                "%d.%m.%Y %H:%M"
            )
            if expiration
            else "30 days"
        )

        api.send(
            subscriber.chat_id,
            (
                "✅ Payment successful!\n\n"
                f"Magicscore {plan.upper()} activated.\n"
                f"Current period: until {end_text}\n\n"
                "Thank you for supporting Magicscore ⚽"
            ),
        )

        self.stdout.write(
            f"Payment activated "
            f"user={subscriber.telegram_user_id} "
            f"plan={plan}"
        )

    def handle_subscription_update(self, subscription):
        sender = subscription.get("user") or {}
        payload = parse_payload(
            subscription.get("invoice_payload")
        )
        state = subscription.get("state")

        if (
            payload is None
            or payload["kind"] != "subscription"
        ):
            return

        subscriber = (
            MagicscoreTelegramSubscriber.objects
            .filter(
                pk=payload["subscriber_id"],
                telegram_user_id=sender.get("id"),
            )
            .first()
        )

        if subscriber is None:
            return

        try:
            row = subscriber.stars_subscription
        except MagicscoreTelegramSubscription.DoesNotExist:
            return

        if state == "canceled":
            changed = row.status != MagicscoreTelegramSubscription.Status.CANCELED
            row.status = (
                MagicscoreTelegramSubscription.Status.CANCELED
            )
            row.auto_renew = False
            if changed:
                record_event(subscriber, "subscription_cancelled")

        elif state == "active":
            row.status = (
                MagicscoreTelegramSubscription.Status.ACTIVE
            )
            row.auto_renew = True

        elif state == "failed":
            row.status = (
                MagicscoreTelegramSubscription.Status.FAILED
            )
            row.auto_renew = False

        elif state == "expired":
            changed = row.status != MagicscoreTelegramSubscription.Status.EXPIRED
            row.status = MagicscoreTelegramSubscription.Status.EXPIRED
            row.auto_renew = False
            if changed:
                record_event(subscriber, "subscription_expired")

        else:
            return

        row.save(
            update_fields=[
                "status",
                "auto_renew",
                "updated_at",
            ]
        )

    def cancel_subscription(
        self,
        api,
        subscriber,
        chat_id,
        language,
    ):
        if subscriber is None:
            api.send(chat_id, "No active subscription.")
            return

        try:
            subscription = subscriber.stars_subscription
        except MagicscoreTelegramSubscription.DoesNotExist:
            api.send(
                chat_id,
                "No Telegram Stars subscription found.",
            )
            return

        if not subscription.initial_charge_id:
            api.send(
                chat_id,
                "Subscription payment identifier not found.",
            )
            return

        api.call(
            "editUserStarSubscription",
            {
                "user_id": subscriber.telegram_user_id,
                "telegram_payment_charge_id": (
                    subscription.initial_charge_id
                ),
                "is_canceled": True,
            },
        )

        was_canceled = subscription.status == MagicscoreTelegramSubscription.Status.CANCELED
        subscription.status = (
            MagicscoreTelegramSubscription.Status.CANCELED
        )
        subscription.auto_renew = False
        subscription.save(
            update_fields=[
                "status",
                "auto_renew",
                "updated_at",
            ]
        )

        if not was_canceled:
            record_event(subscriber, "subscription_cancelled")

        api.send(
            chat_id,
            (
                "✅ Automatic renewal has been canceled.\n\n"
                "Your paid Magicscore access remains active "
                "until the end of the current paid period."
            ),
        )
