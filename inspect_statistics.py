import os
import django

os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "config.settings"
)

django.setup()

from football.models import Match, RawMatchData


match = (
    Match.objects
    .filter(
        raw_data_items__data_type=RawMatchData.DataType.STATISTICS
    )
    .first()
)

if not match:
    print("No match with statistics found")
    raise SystemExit(1)


raw = match.raw_data_items.get(
    data_type=RawMatchData.DataType.STATISTICS
)

print("=" * 80)
print("MATCH:", match)
print("=" * 80)


for period in raw.data.get("statistics", []):

    print()
    print("PERIOD:", period.get("period"))
    print("-" * 80)

    for group in period.get("groups", []):

        print()
        print("GROUP:", group.get("groupName"))

        for item in group.get("statisticsItems", []):

            name = item.get("name")
            home = item.get("home")
            away = item.get("away")

            print(
                f"  {name}: {home} : {away}"
            )
            