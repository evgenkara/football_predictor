# Единственный платный тариф Magicscore PRO — платежи и единый доступ

**Решение 19.10.2026.** Один коммерческий SKU: `MAGICSCORE_PRO_MONTHLY`; ориентировочная цена $5/месяц до проверки мерчанта, налогов и платформенных комиссий. FREE — отсутствие платной подписки, **не отдельный платный тариф**. PLUS — legacy/trial, не предлагается новым пользователям и НЕ автоматически даёт PRO.

## Платформы

- **Web**: Django аккаунт + hosted checkout выбранного и юридически доступного PSP с настоящими recurring-платежами; предварительный shortlist для украинского продавца: LiqPay, WayForPay, Fondy, plata by mono. Проверить merchant eligibility, recurring/tokenization, международные карты, возвраты, валюту, комиссии, KYC, фискализацию и webhook до подключения. Не выбирать Stripe до подтверждения поддерживаемой компании/юрисдикции.
- **Android Google Play**: Google Play Billing subscriptions, если применимы правила Google Play для рынка/программы. Альтернативные биллинговые схемы и ссылки внутри приложения использовать только после юридически точной проверки eligibility и enrollment. Сервер проверяет покупки через Google Play Developer API, уведомления RTDN, продления, паузы, отмены, возвраты. Никаких секретных ключей в приложении.
- **Одна учетная запись**: купил PRO на сайте — получил PRO на Android после авторизации; купил в Android — получил PRO на сайте. При оплате в Google Play показываем в Android статус/управление через Play; веб-покупка управляется у веб-провайдера.

## Серверный контракт

Новые сущности (ещё НЕ реализованы):
- `ProSubscription` — user, sku=PRO_MONTHLY, source={web,google_play}, external_subscription_id(unique scope), status={pending,active,grace,past_due,paused,canceled,expired,refunded,reversed}, current_period_end, canceled_at, verified_at, service_status.
- `PaymentEvent` — provider,event_id unique/idempotent, hash metadata, received_at, verified_at, processing_status; уникальность по (provider,event_id); журналы без персональных платежных реквизитов.
- `ProEntitlement` — вычисляется единой функцией `has_active_pro(user,at)`; имеет валидность по `verified_period_end`, статусу и политике grace, не по возвращению пользователя с checkout URL. Источник должен быть server-verified, в т.ч. webhook signature + provider API verification. Не пытаться выдавать на основании неподтверждённого query param.

Все финансовые события подпись/идентичность провайдера → idempotent transaction → обновление статуса → revoke/grant + audit. Duplicate event, out-of-order renewal, chargeback, refund и subscription restoration должны быть тестированы. Нет необоснованного бесконечного grace period. Никакого хранения PAN/CVV.

Пользовательский flow:
1. Войти/зарегистрироваться → PRO тариф → hosted checkout/Play Billing.
2. Сервер подтверждает оплату → выставляет `PRO` → немедленный доступ в обеих средах.
3. В настройках: действующая подписка, дата следующего списания, провайдер, ссылка управления, отмена, восстановление покупки.
4. Отмена регулярного списания НЕ отнимает уже оплаченный период; refund/reversal может отнять право согласно правилам возврата. После окончания периода — FREE.
5. Платёжная страница/реклама и платежный приём — только после квалификации аналитики и полноценной FREE/PRO server gating.

**Важно:** текущие `ProductEntitlementService` и TelegramSubscriber с FREE/PLUS/PRO — legacy. Новый платежный источник истины не должен полагаться на Telegram или устаревшую PLUS-логику. Не удалять legacy-поля до миграционной карты старых пользователей.

## Тест приемки

PRO после платежа доступен и в web, и в Android; двойные webhooks не дублируют подписку; нет доступа до авторизованного confirmation; отмена сохраняет оплаченный доступ; отказ/возврат/истечение снимают право; обход через API/SSR/CDN закрыт; раздельные payment credentials в окружении; журнал без секретов.

**Статус:** продуктовая спецификация. Ни merchant account, ни реальные платежи, ни Google Play Billing пока не интегрированы.
