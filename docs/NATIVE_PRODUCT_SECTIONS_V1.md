# Magicscore — карточки игроков, история клубов и дополнительные факты матча

**Поставка:** Native Product Sections v1. Только read-only PostgreSQL, ноль provider HTTP и новых запросов, ноль изменений прогнозных моделей и DB-схемы.

## Реальные экраны

- Team Center → Состав: ссылки на карточки только игроков подтверждённого API-Football состава, когда сам профиль уже доставлен.
- Team Center → Клуб и история: тренеры по точному native team ID; переходы игроков с датами и обеими командами; зарегистрированные сообщения о травмах по протоколам. История травмы не означает текущий статус.
- Player Center → /players/api-football/<id>/: имя, национальность, возраст, рост, вес, сезонная статистика (матчи/минуты/голы/передачи), переходы, сообщения о травмах.
- Match Center: счёт первого тайма, дополнительного времени и серии пенальти по проверенному canonical fixture, если источник его опубликовал.
- Android/Product API v1: GET /api/v1/players/api-football/<id>; optional native_activity в ответе команды и period_scores в ответе матча. Старые JSON-ответы без новых данных остаются прежними.

## Правила

1. API-Football и BSD player ID **не объединяются** по имени или совпадению числа; только собственный provider-native идентификатор.
2. Клубный native ID берётся из canonical ExternalTeamId(api_football); все transfers/injuries проверяют совпадение player и team id внутри исходного JSON.
3. Исторические травмы имеют дату матча; не выдавать их за актуальный диагноз.
4. Публично выводятся только whitelisted факты; весь JSON остаётся доступен в продуктовой базе для будущих возможностей.
5. Не приписывать /fixtures/events или дополнительные endpoints к текущей проекции, если они ещё не нормализованы. Существующий Match Center по-прежнему выводит свои verified events/stats.
6. Сведения о клубных событиях извлекаются пакетно по индексированным native player IDs; никаких HTTP при рендере.

## Единственная полная проверка

~~~bash
python -B manage.py check
python -B manage.py makemigrations --check --dry-run
python -B manage.py test web.test_native_player_product web.test_provider_product_enrichment api.test_product_api_v1 --noinput
MAGICSCORE_WEB_EXPECTED_REF="$(git rev-parse HEAD)" bash scripts/build_web_only_candidate.sh
~~~

**Релиз:** через существующий web deployer после успешного gate, без миграций, новых API-запросов или перезапуска архиваторов.