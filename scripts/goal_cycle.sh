#!/usr/bin/env bash
set -euo pipefail
cd /data/projects/football_predictor

PY=.venv/bin/python
export TZ=Europe/Kyiv

USED=$("$PY" manage.py shell -c "
from datetime import timedelta
from django.utils import timezone
from django.db.models import Sum
from provider_data.models import ProviderFetchRun
x=ProviderFetchRun.objects.filter(
 provider__slug='goal_api',
 started_at__gte=timezone.now()-timedelta(hours=24)
).aggregate(n=Sum('request_count'))['n']
print(int(x or 0))
" | tail -1)

if ! [[ "$USED" =~ ^[0-9]+$ ]]; then
  echo "GOAL: quota audit failed"
  exit 1
fi

if (( USED >= 600 )); then
  echo "GOAL: safety budget reached ($USED), skipping"
  exit 0
fi

for DAY in \
  "$(date -d yesterday +%F)" \
  "$(date +%F)" \
  "$(date -d tomorrow +%F)"
do
  echo "GOAL fixtures: $DAY"
  "$PY" manage.py collect_goal_api \
    --date "$DAY" \
    --limit 100 \
    --max-pages 20 \
    --sleep 0.4
done

"$PY" manage.py collect_goal_api_details \
  --date "$(date -d yesterday +%F)" \
  --limit 30 \
  --adaptive \
  --sleep 0.4
