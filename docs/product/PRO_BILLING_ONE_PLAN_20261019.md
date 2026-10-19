# Magicscore — единый PRO-тариф, web + Android, v1

Дата 19.10.2026. Проект системы платежей; **платежи не включены**, нет merchant credentials, SDK и транзакций. Выпустить ПОСЛЕ готовности PRO Analytics 2.0 и проверки безопасности доступа.

## Единственный платный продукт

- FREE — матчи, результаты, LIVE, составы, статистика, форма, просмотр ранее опубликованных PRO-прогнозов после финала.
- **PRO monthly** — один платный план для действующего предматчевого PRO Analytics на сайте и Android. Целевая цена ≈5 USD/месяц, юридическое оформление, финальная валюта/НДС/комиссии и фактическая доступность зависят от продавца и checkout.
- **Нет продаваемых PLUS, VIP или PRO+**. Существующие PLUS trial/старые аккаунты оставить как историческую совместимость, не давать им новый PRO access автоматически. Никаких новых продаж Telegram тарифов.
- Продуктовый ID: `magicscore_pro_monthly`, логический тариф `pro`; site/Google Play SKUs привязать к нему. Нельзя полагаться на 1:1 USD для другой валюты без эквайринга.

## Один аккаунт — несколько каналов оплаты

Django User — главный id покупателя. Пользователь логинится с тем же аккаунтом на сайте и Android. Источник оплаты не определяет уровень доступа: его определяет агрегированное server-side право `pro` с `valid_until` и состоянием платежа.

Хранение в новой самостоятельной модели, не через Telegram subscription:
- `BillingProduct`: 1 активный продукт `magicscore_pro_monthly`, price_version, region/currency;
- `BillingOrder`: UUID, user FK, provider [LIQPAY_WEB, GOOGLE_PLAY], provider_order_ref (UNIQUE per provider), amount_minor + currency, status [CREATED, PENDING, PAID, FAILED, REFUNDED], expires_at;
- `BillingSubscription`: user FK, product FK, provider, provider_subscription_ref UNIQUE, state [PENDING, ACTIVE, GRACE, CANCELED, EXPIRED, REFUNDED, REVOKED], starts_at, paid_through, auto_renew, canceled_at, latest_event_id;
- `BillingEvent`: provider, event_id UNIQUE, received_at, validated_at, processed_at, signature/verification result and *redacted* payload digest, related order/subscription, rejection reason. Idempotent via transactional unique constraint.
- `EffectiveProductEntitlement` optional materialized read model; при конфликте двух подписок PRO активен, если хотя бы ОДНА независимо подтверждена на текущую дату. Возврат из web не аннулирует действительную Google-подписку.

Право PRO никогда не определяется только наличием pending order, callback redirect, self-reported purchase token или cookies. Админские льготы имеют отдельный журнал выдачи.

## Web payment (Украина)

Рекомендуемый первый кандидат — **LiqPay**: официальные документы описывают регулярные платежи и подписки, callback и отмену. Перед интеграцией подтвердить тип юрлица/ФОП, merchant approval, юрисдикции плательщиков, стоимость, условия автосписания и тестовый режим. Не утверждать активацию merchant аккаунта заранее.

Последовательность: POST authenticated checkout (CSRF) -> BillingOrder CREATED -> server builds signed hosted checkout -> 3DS/card processing у провайдера -> callback **signature verified** + provider-side status validation -> transaction atomic: BillingEvent recorded exactly once, PAID subscription advanced -> entitlement PRO. Redirect success — только информирует `pending/confirmed`; не выдаёт PRO. Chargebacks/refunds/cancel/expire через подписанные callbacks + reconciliation job, короткая backoff очередь. Карту, CVV и токены PAN не хранить на сервере.

Обязательные страницы: тариф PRO, условия рекуррентного платежа и списания/возврата, история платежей, отмена автообновления, support/contact, политика конфиденциальности. В пользовательском интерфейсе дата списания, цена и кнопка отключения автопродления.

## Android через Google Play

Стандартный путь при публикации в Google Play — **Google Play Billing** для цифровой подписки; другие способы и ссылки на внешнюю оплату в приложении разрешены только при выполнении актуальных региональных условий/подключении соответствующей программы. Для первой версии **не вставлять WebView с LiqPay как обход биллинга**.

Google product ID/base plan `magicscore_pro_monthly`, billing flow -> Android передаёт purchaseToken backend -> backend сверяет через Google Play Developer API `purchases.subscriptionsv2.get` -> привязывает verified purchase к тому же Django user -> acknowledge purchase -> transaction записывает event и срок действия. Google RTDN (Pub/Sub) + ежедневная reconciliation проверяют renewals, hold/grace/paused/refund/revoke/cancel/expire. Android не предоставляет доступ по локальному purchase response.

Обязательны anti-replay purchase-token ownership, дедупликация Google RTDN `messageId`, обработка продления и восстановления покупок. Отмена автопродления не означает немедленную потерю доступа до оплаченного конца периода.

Покупка с сайта даёт доступ в Android после входа; покупка в Android даёт доступ на сайте. Цены в Google Play и на сайте могут отличаться вследствие платформенных сборов и локальных правил, но тариф PRO единственный.

## Рекомендуемые API

- GET `/api/v1/me/subscription`: `plan=free|pro`, valid_until, source, renews_at, auto_renew, status; никогда не выдавать секреты платёжного провайдера.
- POST `/api/v1/billing/web/checkout` (authenticated, CSRF, idempotency-key).
- POST `/api/v1/billing/webhook/liqpay` (public delivery, signature + back-channel; no session auth).
- POST `/api/v1/billing/google/verify` (authenticated purchaseToken; back-channel validation).
- POST `/api/v1/billing/google/rtdn` (authenticated Pub/Sub push).
- POST `/api/v1/billing/subscription/cancel` (authenticated, cancel own channel only).
- GET `/api/v1/billing/history` (authenticated, only own orders).

## Безопасность и готовность к live-payments

Запрещено включать реальные платежи до тестов: signature forgery/replay, duplicate webhook, late/failed/chargeback, price & currency mismatch, linked accounts/another user's token, expired subscription, re-subscribe, simultaneous web+Android purchases, cancellation+restore, payment failure, API cache leakage and cross-account auth. Секреты merchant и Google service account — вне GitHub/release archive. Ни один локальный тест не должен делать реальные списания.

Product launch gate: готова PRO аналитика и серверная изоляция, web FAQ/terms/cancel/refund опубликованы, merchant approved, Google Play Console setup и merchant policies verified, WEB/ANDROID sandbox E2E PASS, production payments enabled только явным отдельным флагом.

## Ссылки на первичные правила

- LiqPay recurring: https://www.liqpay.ua/en/doc/api/internet_acquiring/subscription?tab=0
- LiqPay callback: https://www.liqpay.ua/doc/api/callback
- Play Payments policy: https://support.google.com/googleplay/android-developer/answer/9858738
- Google Play subscription lifecycle: https://developer.android.com/google/play/billing/lifecycle/subscriptions
- Google Play backend verification: https://developer.android.com/google/play/billing/backend
