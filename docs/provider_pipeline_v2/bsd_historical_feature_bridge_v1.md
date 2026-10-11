# BSD Historical Feature Bridge v1

Срез данных: `2026-10-11T10:00:00Z`. Bridge не подключён к Prediction Engine,
не обучает модели и не изменяет product/market tables.

## Главный вывод

BSD даёт пригодные прематчевые признаки истории предыдущих матчей, но только
для прогнозов, cutoff которых наступил после фактического сбора BSD RAW.

- Для 2 753 исходных исторических candidates честное покрытие
  `OBSERVED_AS_OF` равно нулю: BSD receipts были собраны позднее их T24 cutoff.
  Использовать эти признаки в историческом as-of backtest нельзя.
- В области `RETROSPECTIVE_RECONSTRUCTED` признаки удаётся восстановить для
  1 837 из 2 753 матчей, где BSD закрывает хотя бы один пробел API-Football.
  Этот результат пригоден для исследования истории команд, но не для оценки
  прошлой prospective-модели.
- Для 967 будущих canonical matches, уже достигших своего T24 cutoff к моменту
  snapshot, 231 имеет хотя бы один причинно доступный BSD-признак. В 225 матчах
  BSD закрывает реальный feature gap API-Football.

Тем самым полезность доказана на prospective T24 preview, а не количеством RAW.

## Causal policy

Для каждого target используется только source match, для которого:

```text
source.kickoff + 3h <= target.prediction_cutoff < target.kickoff
```

В `OBSERVED_AS_OF` дополнительно обязательно:

```text
source_receipt.fetched_at <= target.prediction_cutoff
```

Builder выбирает последний receipt, реально доступный к cutoff. Более поздний
update не может заменить раннее наблюдение. Target match никогда не входит в
собственную историю. В snapshot сохранены `first_seen_at`, каждый `fetched_at`,
snapshot ID и исходный SHA256.

`RETROSPECTIVE_RECONSTRUCTED` игнорирует исторический availability cutoff, но
явно имеет `prospective_scoring_allowed=false` и
`honest_historical_backtest_allowed=false`. Будущий preview физически строится
только в `OBSERVED_AS_OF`.

## Признаки

Для home и away team рассчитываются окна 3, 5 и 10 предыдущих матчей:

- strict actual xG for/against;
- shots, shots on target, shots inside box;
- possession, corners, passes и accurate passes;
- big chances и touches in penalty area;
- tackles, interceptions и recoveries;
- attack/defence strength blocks для общего и home/away venue history;
- стабильность стартового состава как средний Jaccard соседних observed XI;
- player aggregates: weighted rating, key passes, shots, shots on target,
  expected assists, tackles, interceptions и recoveries.

Player aggregate публикуется только при наличии как минимум трёх match-level
observations в окне. Player xG не используется, потому что player endpoint не
даёт надёжного признака estimated/actual. Для каждого scalar сохраняются
`observations` и `missing`; отсутствие остаётся `null`, наблюдавшийся ноль — `0`.

## Future T24 coverage

Ниже coverage last-5 по каждой стороне среди 967 targets. Incremental означает,
что BSD feature существует, а соответствующий API-Football feature отсутствует.

| Feature | BSD home / away | API home / away | Incremental home / away |
| --- | ---: | ---: | ---: |
| strict actual xG for | 114 / 115 | 73 / 72 | 45 / 48 |
| shots for | 111 / 117 | 105 / 115 | 9 / 6 |
| possession for | 165 / 178 | 106 / 119 | 61 / 62 |
| lineup stability | 141 / 154 | 112 / 125 | 31 / 29 |
| player weighted rating | 87 / 86 | 93 / 92 | 0 / 0 |

Player rating сам по себе не даёт incremental coverage; это сохранено как
отрицательный результат. Дополнительная ценность player stats находится в
полях, которых нет в локальном API-Football представлении, например recoveries
и expected assists, и требует отдельной model-value проверки до допуска.

Для home-side last-5 strict xG глубина истории распределена так: 853 targets без
наблюдений, 6 с одним, 17 с двумя, 21 с тремя, 32 с четырьмя и 38 с полными пятью.
Для shots полные пять observations имеют 68 home и 63 away targets; для lineup
stability полные четыре пары — 95 home и 93 away; для player rating полные пять
матчей — 64 home и 58 away.

Возраст последнего доступного BSD observation относительно T24 cutoff:
median `30.22h`, p90 `51.93h`, maximum `82.38h` по 411 team-side observations.

## Frozen inputs и сравнение API-Football

Read-only exporter проверил 21 734 точных latest snapshot из предыдущего frozen
coverage и нормализовал 22 033 локальных receipts по 8 372 canonical matches.
Сохранены 7 055 API-Football statistics matches и всего 8 325 matches хотя бы с
одной сравнимой API feature family, включая lineups/player stats.

Identity допускается только из frozen one-to-one safe graph. Unsafe row,
ambiguous mapping или две BSD identity на один canonical match приводят к
остановке экспорта.

## Артефакты

- `input/source_observations.jsonl.gz` — нормализованные BSD observations с
  availability и RAW provenance.
- `input/api_observations.jsonl.gz` — сопоставимое API-Football history.
- `input/targets.jsonl.gz` — 2 753 historical и 967 future T24 targets.
- `input/snapshot_manifest.json` — SHA256 входов и frozen inventory.
- `output/historical_features.jsonl.gz` — обе области для historical targets.
- `output/future_t24_preview.jsonl.gz` — только `OBSERVED_AS_OF`.
- `output/future_t24_samples.json` — 20 читаемых примеров.
- `output/feature_coverage_report.json` — coverage каждого feature path,
  incremental coverage, глубина истории и возраст observations.
- `output/reproducibility_manifest.json` — SHA256 результатов.

## Воспроизведение

DB используется только первым этапом и только в транзакции
`default_transaction_read_only=on`:

```bash
/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/export_bsd_historical_feature_inputs.py \
  --env-file /data/projects/football_predictor/.env \
  --coverage artifacts/bsd_historical_value_p2/match_capability_coverage.jsonl.gz \
  --candidates artifacts/bsd_historical_value_p2/feature_pipeline_candidates.jsonl.gz \
  --historical-manifest artifacts/bsd_historical_value_p2/reproducibility_manifest.json \
  --output-root artifacts/bsd_historical_feature_bridge_v1/input \
  --as-of 2026-10-11T10:00:00Z
```

После этого pure builder не импортирует Django или PostgreSQL:

```bash
/data/projects/football_predictor/.venv/bin/python \
  scripts/provider_research/bsd_historical_feature_bridge.py \
  --input-root artifacts/bsd_historical_feature_bridge_v1/input \
  --output-root artifacts/bsd_historical_feature_bridge_v1/output
```

Итоговые ограничения: HTTP `0`, DB writes `0`, production changes `0`, model
retraining `false`. Market Consensus, Official Picks, 72-hour campaign и Odds
Coverage P2 не изменялись.
