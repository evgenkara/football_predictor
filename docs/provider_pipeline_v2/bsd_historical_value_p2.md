# BSD Historical Value P2

Срез отчёта: `2026-10-11T10:00:00Z`. Режим выполнения: только чтение локального
RAW и PostgreSQL-сессия с `default_transaction_read_only=on`.

## Вывод

Полный локальный архив BSD действительно даёт новое историческое покрытие поверх
API-Football. После безопасного canonical mapping найдены 8 372 завершённых матча
и 26 927 последних пар «матч × capability». Реальное дополнительное покрытие:

| Capability | Полезно в BSD | Полезно как история | Новое против API-Football |
| --- | ---: | ---: | ---: |
| statistics | 7 280 | 7 280 | 700 |
| strict actual xG | 2 161 | 2 161 | 1 215 |
| lineups | 4 193 | 4 193 | 595 |
| events | 5 065 | 5 065 | 561 |
| player stats | 6 892 | 6 892 | 1 937 |

Главный подготовленный результат — 2 753 уникальных canonical matches с хотя бы
одним дополнительным сигналом, после исключения friendly competitions. Это
кандидаты для offline feature engineering, а не допуск в продукт: в экспорте у
каждого кандидата стоят `production_admitted=false` и
`automatic_training_enabled=false`.

## Охват архива и identity safety

Проверены все 29 552 BSD receipt в ProviderRawSnapshot, суммарно 1 728 402 903
байта payload. Дополнительно просканирован 101 filesystem metadata receipt из
трёх локальных архивов; 96 из них являются зеркалами DB snapshots и повторно не
считались. Все 100 уникальных локальных content hash валидны.

Identity graph содержит 180 239 `is_safe` links. В анализ допускается только
ссылка без решения `ambiguous` и без второй safe BSD-ссылки на тот же canonical
match. В текущем срезе оба конфликта равны нулю. Для каждой строки сохранены
canonical ID, BSD event ID, API-Football fixture ID, snapshot ID, SHA256,
identity version, causal timestamp и normalization quality.

19 709 строк «матч × capability» имеют `bsd_global_identity_v3`; 7 218 старых
safe links не содержат записанную identity version. Кандидаты из второй группы
помечены `shadow_needs_identity_version_provenance` и не должны автоматически
переходить дальше offline review.

Полная таблица по турнирам, сезонам и capabilities находится в
`league_season_capability_coverage.csv`. Крупные non-friendly приращения включают:

| Лига / сезон | Capability | Новых матчей |
| --- | --- | ---: |
| FA Cup / 2026 | events | 238 |
| K League 1 / 2024 | player stats | 160 |
| National League / 2026 | player stats | 143 |
| USL Championship / 2026 | player stats | 140 |
| K League 1 / 2025 | player stats | 125 |
| National League / 2026 | lineups | 95 |
| National League / 2026 | statistics | 71 |

## Causal coverage

Все полезные detail payload в этом архиве доступны только как post-match truth:

| Capability | Direct pre-kickoff | История для следующих матчей |
| --- | ---: | ---: |
| statistics | 0 | 7 280 |
| lineups | 0 | 4 193 |
| events | 0 | 5 065 |
| player stats | 0 | 6 892 |

Даже состав не считается prematch-признаком, если его receipt получен после
kickoff. Поле `available_for_predictions_after` равно более позднему из kickoff
и `fetched_at`; это предотвращает leakage при временном split. Статистика, xG,
события и player stats рассматриваются только как история предыдущих матчей.

## Расследование xG

В 8 670 statistics receipts числовая пара xG опубликована 6 616 раз. Из них
4 455 явно помечены BSD как estimated и исключены; 2 161 имеют явный
top-level `xg_estimated=false` и принимаются как strict actual. Ещё 2 054 receipt
не содержат пары. 1 283 receipt имеют противоречивые estimation flags; это
диагностический subset, который также не принимается.

Ранее сохранённый compact replay заявлял для BSD event `216373` значения
`1.33/1.41`. Текущий immutable snapshot `32458` содержит `2.29/2.01` и
`xg_estimated=true`. Старые значения не воспроизводятся по RAW и поэтому не
могут служить доказательством actual xG. Ноль в прежней малой выборке объясняется
не отсутствием xG во всём архиве, а одновременно узкой выборкой и необходимостью
отделить опубликованный estimated xG от actual: полный архив содержит 2 161
строгую actual-пару.

## План будущих endpoint-запросов

Ничего не запрашивалось. План построен только для safe, non-friendly,
завершённых матчей с реальным пробелом API-Football и без предыдущей попытки
соответствующего BSD endpoint.

| Endpoint | Planning candidates | Полезных ответов на 100 по архиву |
| --- | ---: | ---: |
| statistics | 147 737 | 86.96; strict actual xG 25.81 |
| player stats | 80 460 | 84.37 |
| lineups | 7 613 | 80.74 |
| events | 3 789 | 97.54 |

Это ожидаемая ценность, а не разрешение на расход квоты. Экспортированы только
200 верхних planning candidates; у всех `http_approved=false` и
`quota_confirmed=false`. Выполнение допустимо лишь после отдельного подтверждения
общей account quota и межпроцессной reservation с 72-часовым collector.

## Артефакты и воспроизведение

- `historical_value_report.json` — машинный итог и xG investigation.
- `match_capability_coverage.jsonl.gz` — построчная causal/API comparison.
- `league_season_capability_coverage.csv` — покрытие по лигам и сезонам.
- `feature_pipeline_candidates.jsonl.gz` — только offline feature candidates.
- `endpoint_value_plan.json` — future planning, без исполнения.
- `reproducibility_manifest.json` — входная политика, as-of и SHA256 результатов.

Команда воспроизведения:

```bash
/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/analyze_bsd_historical_value.py \
  --env-file /data/projects/football_predictor/.env \
  --output-root artifacts/bsd_historical_value_p2 \
  --as-of 2026-10-11T10:00:00Z \
  --request-candidate-limit 200 \
  --extra-raw-root artifacts/bsd_targeted_enrichment_v1 \
  --extra-raw-root /data/staging/magicscore_provider_autonomous_v1 \
  --extra-raw-root artifacts/provider_test_launch_20261010 \
  --prior-xg-report \
    artifacts/provider_test_launch_20261010/bsd_football/offline_replay.json
```

Execution counters подтверждены отчётом: HTTP `0`, quota units `0`, database
writes `0`, production writes `0`, model retraining `false`, product admission
`false`. Файлы и timers 72-часовой кампании, P2 Odds Shadow, GOAL и OddsPapi не
изменялись.
