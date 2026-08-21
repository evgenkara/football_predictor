import os
import django

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings"
)

django.setup()

from football.models import Match, RawMatchData


matches = Match.objects.filter(
    raw_data_items__data_type=RawMatchData.DataType.STATISTICS
).distinct()

all_stats = set()

for match in matches:

    raw = match.raw_data_items.get(
        data_type=RawMatchData.DataType.STATISTICS
    )

    for period in raw.data.get("statistics", []):

        if period.get("period") != "ALL":
            continue

        for group in period.get("groups", []):

            for item in group.get(
                "statisticsItems",
                []
            ):
                name = item.get("name")

                if name:
                    all_stats.add(name)


print("=" * 80)
print("UNIQUE STATISTICS ITEMS")
print("=" * 80)

for name in sorted(all_stats):
    print(name)

print()
print("=" * 80)
print("TOTAL:", len(all_stats))
print("=" * 80)
