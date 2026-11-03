# Magicscore Control Center v2

`/control/` — закрытая read-only панель Django-superuser. Браузер и heartbeat не обращаются к футбольным API и не выполняют SSH. VPS хранит не более 288 снимков; JSON payload ограничен 48 KiB, HTTP body — 64 KiB.

## Доказательства и unknown policy

- `Full Product Sync` получает `OK` только из атомарного `full_product_sync_v1.receipt.json`, записанного после свежего remote importer log и точной строки `PRODUCT_SYNC_ACK schema=5 kind=product_snapshot_v1 result=success`. Успешный exit systemd, локальная строка `TRANSFERRED` и старый `last-run.log` не являются ACK.
- `Карьеры`, `Игроки`, `Архив` имеют независимые курсоры и receipts. Receipt появляется только после цепочки `export → rsync → свежий remote log → exact schema-6 ACK → atomic cursor update`. Опциональный `career_preoct_replay` остаётся отдельным и в основную карьерную метрику не входит.
- Каждый receipt содержит только bounded allowlist: время ACK/получения, schema/kind, случайный run id, SHA-256 переданного gzip, число объектов, а для потоков — cursor и накопительный счётчик реально ACK-объектов. Секретов, SSH paths и логов в telemetry нет.
- `cursor delta` считается относительно предыдущего v2 heartbeat. Динамика 1h/24h считается на VPS только при наличии более старого снимка и монотонного `records_acked_total`; иначе показывается `—`, а не ноль.
- `OK` без полного receipt запрещён валидатором. Нет receipt или надёжного backlog signal — `не подтверждено`; просроченный ACK — `устарело`; доказанная ошибка unit — `проблема`. Пустая очередь не объявляется обработанной без отдельного дешёвого доказательства backlog.
- Heartbeat старше 10 минут означает `нет связи`. Порог свежести ACK: Full Sync 7 часов, каждый provider stream 30 минут.

Schema v1 остаётся принимаемой и отображаемой. Schema v2 добавляет четыре доказательные линии; HMAC-SHA256, пяти­минутное replay-window, admin-only доступ и retention не изменены.

## Безопасное обновление: web first, local second

Production deployment не является частью PR. После merge использовать полный SHA из `main`.

1. На VPS создать обычный immutable web-only release штатным deploy-процессом, сделать backup и применить миграцию `web.0005_controltelemetry_schema_v2`. Не менять importer, Product Sync timers и collector timers. Проверить `manage.py check`, web product tests, health и что legacy schema-v1 heartbeat всё ещё принимается.
2. Убедиться, что `/control/` доступен только superuser, прошлый v1 snapshot отображается, а `MAGICSCORE_CONTROL_INGEST_SECRET` не изменился. При проблеме вернуть symlink на предыдущий release; новая constraint принимает v1, поэтому потеря связи не требуется.
3. Только после web-проверки установить на локальном runtime известный SHA адресных файлов telemetry и delivery scripts, сохранив незакоммиченную odds-правку. Не переключать/очищать грязное дерево и не перезапускать сборщики.
4. Выполнить dry-run без HTTP: `.venv/bin/python -B manage.py send_control_telemetry`. Затем один ручной heartbeat: `.venv/bin/python -B manage.py send_control_telemetry --send --timeout 5`.
5. В `/control/` проверить persisted schema=2, четыре отдельные карточки и отсутствие ложного `OK` там, где receipt ещё не создан. Существующий heartbeat timer менять или включать заново не требуется.
6. Receipts создадутся только следующими штатными успешными delivery runs. Не запускать Full Sync ради зелёной панели и не обходить общий lock.

Rollback локальной части: вернуть только адресные telemetry/delivery scripts предыдущего SHA и выполнить ручной schema-v1 heartbeat старым отправителем. Rollback VPS: штатно вернуть предыдущий immutable web release; таблица snapshots не участвует в Product Sync и collector database.
