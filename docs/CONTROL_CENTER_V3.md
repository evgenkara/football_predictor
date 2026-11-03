# Magicscore Control Center v3

`/control/` остаётся superuser-only read-only страницей. Schema v3 добавляет
достоверное разделение provider quota и local ledger, registry фактически
установленных локальных systemd units, готовые data markers и компактные
отчёты моделей. Ingest продолжает принимать schema v1/v2; ACK schema 5/6/7 и
курсоры `career/player/archive` не изменены.

## Источники и ограничения

- Heartbeat не вызывает provider HTTP, не запускает Django model reporters,
  обучение, settlement или SSH. Читаются только systemd metadata, `/proc`,
  kernel thermal sensors и allowlisted JSON/receipt до заданного размера.
- `provider_remaining/provider_used` остаются `null`, если ledger не сохранил
  точное значение ответа `/status`. Текущий `ledger_remaining` не называется
  provider-confirmed. `full_archive` учитывается один раз; его reporting labels
  `player_career/calendar` не складываются повторно.
- Collector `active/running`, успешный завершённый exit и `data_fresh_at` —
  разные поля. Для unit без явного useful-data marker freshness остаётся
  неизвестной. Policy-disabled timer не создаёт ложный инцидент.
- Модельные строки читаются из allowlist существующих отчётов: prospective,
  frozen historical cohort и отдельный holdout backtest. Cohort всегда указан
  явно; отсутствующие real price, aligned baseline,
  probability metric, CLV, interval или settlement timestamp остаются `N/A`.
  GET `/control/` ничего не пересчитывает.
- VPS system telemetry не создаётся через SSH: без существующего trusted
  snapshot она отображается как `missing`.

## Безопасный web-only release

1. После merge взять точный commit `main`, выполнить полный web gate и собрать
   immutable web-only candidate штатным `scripts/build_web_only_candidate.sh`.
2. На VPS штатный deploy сначала создаёт backup БД, устанавливает server-side
   release, применяет `web.0006_controltelemetry_schema_v3`, выполняет health и
   smoke. Старые schema v1/v2 heartbeat продолжают приниматься.
3. Только после проверки VPS установить sender-файлы того же SHA в локальный
   `/data/projects/football_predictor`, не затрагивая
   `collect_api_football_odds.py`, receipts и runtime artifacts. Выполнить dry
   run без HTTP, затем один ручной HMAC heartbeat и проверить schema v3,
   три ACK/cursor и LIVE Delta на `/control/`.
4. Существующий `magicscore-control-heartbeat.timer` не пересоздавать и не
   менять расписание. Production в рамках PR не изменяется.

Rollback: сначала вернуть локальный sender на предыдущий SHA (schema v2),
затем при необходимости штатно переключить VPS symlink на прошлый immutable
release. Миграция v3 назад не обязательна для rollback: constraint принимает
v1/v2, а telemetry snapshots не участвуют в Product Sync.
