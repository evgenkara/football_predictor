# Magicscore: постоянная историческая доставка Match Center RAW

## Статус

**По умолчанию выключена.** Это код для PR/предварительного тестирования.
Он НЕ меняет запущенные systemd units, базу VPS или квоты провайдеров.

- `recent`: матчи последних 45 дней, завершённые минимум 72 часа назад, до 12 матчей/час.
- `archive`: весь завершённый архив старше 72 часов, до 24 матчей/час.
- Единица очереди — канонический Match PK, курсор — PK записи `football.RawMatchData`.
- Выбираются только непустые `api_football` RAW-ответы, дополнительно переносится уже существующий verified multisource и player-RAW для выбранных матчей. HTTP к футбольным API: 0.
- Перенос выполняется через существующий `magicsync`/`magicscore-product-import.service`, схема 5, общая блокировка Product Sync. Команда передаёт существующие зависимости и RAW только для 72h+ завершённых матчей; блоки прогнозов, LIVE clock и таблиц исключены.
- Cursor продвигается **только после** проверки SHA-256 файла на VPS, свежего лога и точного schema-v5 ACK. Сбой/таймаут сохраняет старую позицию. Повторение безопасно через штатные upsert.
- По окончании прохода `recent` делает паузу 24 ч, `archive` — 7 дней. Затем повторный проход обнаружит обновлённые RAW по старым PK. Два независимых checkpoint-файла находятся в `artifacts/provider_product_delivery/history_raw_{lane}_v1.json`.
- В одном пакете максимум 20 матчей и 8 MiB gzip; по умолчанию 12 матчей (опциональная `MAGICSCORE_HISTORY_RAW_BATCH`, 1..20). При превышении лимита партия автоматически уменьшается, курсор откатывается к её концу. На VPS не нужен новый код: импорт использует штатный v5.

## Проверки до включения

В **изолированной чистой копии** репозитория с актуальным main:

```bash
python3 -m unittest discover -s tests/safe -p 'test_historical_raw_queue.py' -v
bash -n scripts/magicscore_historical_raw_push.sh
python3 -m py_compile scripts/magicscore_historical_raw_state.py predictions/services/historical_raw_delivery.py predictions/management/commands/export_magicscore_historical_raw.py
.venv/bin/python -B manage.py check
```

Ручной read-only EXPORT в новую директорию, без VPS, данных провайдеров и cursor update:

```bash
mkdir -p /tmp/magicscore_history_preview
.venv/bin/python -B manage.py export_magicscore_historical_raw \
  --lane recent --after-id 0 --limit 3 \
  --output /tmp/magicscore_history_preview/preview.json.gz \
  --meta /tmp/magicscore_history_preview/preview.meta.json
```

Посмотреть manifest, убедиться, что нет LIVE/предсказаний и пакет небольшой. Только после проверки основного live-delta импорта и текущего VPS importer schema=5 планировать включение.

## Включение после согласованного окна

Ниже **пример команд для владельца** после тестов, обновления локального main и review PR. НЕ выполнять во время активного Full Product Sync. Состояние LIVE/провайдерских курсоров не затрагивается:

```bash
sudo install -m 0644 deploy/systemd/magicscore-historical-raw@.service /etc/systemd/system/
sudo install -m 0644 deploy/systemd/magicscore-historical-raw-recent.timer /etc/systemd/system/
sudo install -m 0644 deploy/systemd/magicscore-historical-raw-archive.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now magicscore-historical-raw-recent.timer
# archive включать после подтверждения recent
sudo systemctl enable --now magicscore-historical-raw-archive.timer
```

Проверка:

```bash
systemctl list-timers --all '*historical-raw*'
systemctl status 'magicscore-historical-raw@recent.service'
cat artifacts/provider_product_delivery/history_raw_recent_v1.json
```

Откат без воздействия на LIVE:

```bash
sudo systemctl disable --now magicscore-historical-raw-recent.timer magicscore-historical-raw-archive.timer
```

Не включайте сразу, если постоянная FULL/LIVE/PROVIDER доставка работает нестабильно или если текущая локальная ветка содержит незафиксированные изменения критичных delivery-файлов. В этом случае очередь корректно остановится.

## Известные ограничения

Курсор подтверждает успешный импорт, но не гарантирует полноту статистики у поставщика: два RAW-объекта могут содержать пустые значения. Подтверждение публичного HTML и GSC — отдельный gate. Архивная доставка не исправляет плохой SEO-текст автоматически. Не копируем `MatchStatistics` отдельно; сайт использует `RawMatchData` и существующие резервные источники. Для отсутствующих на VPS матчей штатный пакет переносит связанные team/tournament/season/Match записи; поэтому необходимы сухие проверки импортера и предварительный мониторинг изменений зависимостей.