import os
from datetime import timedelta
import time

import httpx

from django.core.management.base import BaseCommand
from django.utils import timezone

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
from predictions.services.telegram_payments import (
    SUBSCRIPTION_PERIOD,
    activate_payment,
    make_payload,
    parse_payload,
    plan_price,

)


BOT_STATE_NAME = "magicscore_predictions_bot"

TRIAL_DAYS = 14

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

    def send(self, chat_id, text):
        self.call(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": text,
            },
        )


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

        if command == "/start":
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
                    plan=MagicscoreTelegramSubscriber.Plan.PLUS,
                    plan_expires_at=trial_expires_at,
                    start_after_snapshot_id=current_max,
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

            api.send(
                chat_id,
                welcome_text,
            )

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
            api.send(
                chat_id,
                TEXTS[language]["help"],
            )
            return

        api.send(
            chat_id,
            TEXTS[language]["help"],
        )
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

        # Manual/beta access — no paid expiry.
        if (
            current in {"plus", "pro"}
            and subscriber.plan_expires_at is None
        ):
            api.send(
                chat_id,
                f"✅ Your current plan: {current.upper()}\n"
                "Internal/Beta access.",
            )
            return

        if (
            current in {"plus", "pro"}
            and subscriber.plan_expires_at
            and subscriber.plan_expires_at > timezone.now()
        ):
            api.send(
                chat_id,
                f"✅ Active plan: {current.upper()}\n\n"
                "A second subscription cannot be purchased "
                "while the current one is active.",
            )
            return

        plus_price = plan_price("plus")
        pro_price = plan_price("pro")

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
                                "text": f"⭐ PLUS — {plus_price}",
                                "callback_data": "buy:plus",
                            }
                        ],
                        [
                            {
                                "text": f"💎 PRO — {pro_price}",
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

        if not data.startswith("buy:"):
            api.call(
                "answerCallbackQuery",
                {"callback_query_id": query_id},
            )
            return

        plan = data.split(":", 1)[1]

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

        if (
            current in {"plus", "pro"}
            and (
                subscriber.plan_expires_at is None
                or subscriber.plan_expires_at > timezone.now()
            )
        ):
            api.call(
                "answerCallbackQuery",
                {
                    "callback_query_id": query_id,
                    "text": (
                        f"Active plan: {current.upper()}"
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

        plan, expiration = activate_payment(
            subscriber,
            payment,
        )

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

        if payload is None:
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
            row.status = (
                MagicscoreTelegramSubscription.Status.CANCELED
            )
            row.auto_renew = False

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

        api.send(
            chat_id,
            (
                "✅ Automatic renewal has been canceled.\n\n"
                "Your paid Magicscore access remains active "
                "until the end of the current paid period."
            ),
        )