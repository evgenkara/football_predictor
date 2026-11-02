# Magicscore Control Center v1

`/control/` — закрытая read-only панель для Django-superuser. Она показывает последний принятый heartbeat локального сборщика и не обращается к футбольным API.

## Фактический контракт v1

- `collectors`: `match_center`, `calendar`, `m20_odds`; статус systemd, время последнего подтверждённого успеха/ошибки.
- `quotas`: локальный read-only снимок общего API-Football ledger: `remaining`, настроенный runtime limit, суммарный `used`, mtime ledger. Команда не создаёт и не изменяет ledger.
- `delivery`: подтверждённый результат `product_sync` и `provider_archive`; для `live_delta` показывается только локальный checkpoint с явной пометкой, что это не remote ACK.
- `system`: доступная RAM из `/proc/meminfo`, свободное и общее место файловой системы проекта.

Неизвестное значение остаётся `null`/«—». Heartbeat старше 10 минут отображается как «нет связи». Сервер хранит максимум 288 снимков источника (около суток при пятиминутном таймере); JSON ограничен 48 KiB, HTTP body — 64 KiB.

## Безопасное включение после merge (не выполнено этим PR)

1. Развернуть web release известного SHA штатным web-only deploy с backup и миграцией `web.0004_controltelemetrysnapshot`. В VPS environment добавить одинаковый с локальным агентом случайный секрет длиной не менее 32 bytes как `MAGICSCORE_CONTROL_INGEST_SECRET`. HTTPS обязателен.
2. В локальном `/data/projects/football_predictor/.env` добавить тот же секрет и `MAGICSCORE_CONTROL_INGEST_URL=https://magicscore.pro/control/ingest/`. Не выводить секрет в shell history или журнал.
3. До установки таймера выполнить только dry-run: `.venv/bin/python -B manage.py send_control_telemetry`. Вывод содержит только allowlist-метрики и строку `HTTP=0`.
4. После проверки VPS health выполнить один ручной send: `.venv/bin/python -B manage.py send_control_telemetry --send --timeout 5`, затем войти суперпользователем на `/control/` и проверить время/статусы.
5. Только после ручного подтверждения установить файлы `deploy/systemd/magicscore-control-heartbeat.{service,timer}` в systemd, выполнить daemon-reload и включить timer. Сборщики, их timers и quota policy не перезапускать и не менять.

Rollback: остановить/отключить только новый heartbeat timer, удалить переменные Control Center из environments и вернуть предыдущий web release штатным deploy rollback. Таблица снимков не участвует в Product Sync и не влияет на collector database.
