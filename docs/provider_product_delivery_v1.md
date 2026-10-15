# Magicscore — доставка собранных данных на сайт (v1)

**Дата:** 2026-10-15. **Статус:** код создан, ещё не проверен на локальной БД; VPS не изменён.  
**Зависимость:** полный RAW-архив API-Football/BSD (PR #38). **Окно источника:** с 2026-10-01 UTC.

## Цель

Не ждать завершения огромной очереди архиваторов. Уже сохранённые данные непрерывно доставлять в продуктовую PostgreSQL, сохранять все native JSON-поля даже без UI, не делать provider HTTP на сайте. Использовать действующие механизмы Product Sync, безопасный импорт и один локальный lock.

## Реализация

1. **ProviderProductEntity, migration 0009.** Хранит последний полный JSON для пары provider/entity/native ID/endpoint, source observation/receipt ID, фактический observed_at, SHA256 исходного ответа, pointer и только подтверждённый canonical ID (при его наличии). Новые неожиданные поля JSON не отбрасываются.
2. **Ограниченный пакет.** HTTP=0: локальный архивный cursor по ID наблюдения; максимум 300 native объектов / 12 MB JSON на пакет. SHA256 каждого объекта выявляет изменения по пути доставки. Повторная отправка идемпотентна; устаревший ответ не перезаписывает новый.
3. **Тот же Product Sync**, но отдельный lightweight payload kind=provider_archive_delta_v1, schema_version=6. Обычная синхронизация матчей и прогнозов остаётся v5. Старый VPS importer должен отвергнуть v6, а не молча потерять новые секции.
4. **Тот же защищённый transport:** существующий SSH-ключ, rsync, product.json.gz, magicscore-product-import.service и /tmp/magicscore-product-sync.lock. Локальный cursor-файл обновляется только после успешного завершения удалённой команды импорта.
5. **Opt-in timer:** 10 минут между небольшими партиями; выключен до установки совместимого VPS runtime и миграции. Существующие архиваторы, коэффициенты и прогнозы не меняются.

## Что не копируем на VPS

Полная история оригинальных HTTP receipts и gzip BYTEA остаётся на локальной машине с большим диском. VPS хранит последние полные native объекты, а не весь многолетний журнал неизменяемых HTTP-ответов. Пока доставляются только проиндексированные ProviderArchiveEntityObservation; для эндпоинтов без entity-projection исходные ответы уже сохранены локально, но доставка потребует последующего расширения indexer. **Это первая работающая продуктовая поставка, а не ложное утверждение о 100%-м покрытии всех URL.**

## Одна полная локальная проверка

~~~bash
python -B manage.py check
python -B manage.py makemigrations --check --dry-run
python -B manage.py test provider_data.test_complete_provider_archive provider_data.test_product_delivery --noinput
MAGICSCORE_WEB_EXPECTED_REF="$(git rev-parse HEAD)" bash scripts/build_web_only_candidate.sh
bash -n scripts/magicscore_full_product_from_delivery.sh
bash -n scripts/magicscore_provider_archive_push.sh
~~~

## Порядок безопасного ввода

1. Пройти локальный gate. Мержить PR #38, затем PR доставки. Синхронизировать протестированный git commit с release worktree.
2. На VPS установить web runtime с product_models.py, product_delivery.py, schema-v6 импортёром и миграцией provider_data.0009; проверить прежний v5 импорт без регрессий.
3. Один canary v6-пакет: установить, что JSON со всеми вложенными полями записался на VPS и что при повторе нет дублей. Только после успешного canary разрешать автоматический timer.
4. Запустить локальный magicscore-provider-product-sync.timer. Не трогать действующие API-Football/BSD коллекторы. Следить за cursor, возрастом доставленных данных, ошибками и свободным местом на VPS.
5. Rollback: выключить только новый timer. Прежний Product Sync v5 и архиваторы продолжают работать; данные и архив не очищать.

**Дальше:** подключить доставленные данные к существующим Team Center/Match Center: игроки, рост, вес, национальность, стадионы, судьи, трансферы, травмы, тренеры. Для данных без UI оставить полные JSON-объекты до добавления соответствующих страниц и API; не публиковать непроверенные поля или права провайдеров.
