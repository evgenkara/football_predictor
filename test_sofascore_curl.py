from datetime import date

from curl_cffi import requests


url = (
    "https://www.sofascore.com/api/v1/"
    f"sport/football/scheduled-events/2026-08-09"
)

response = requests.get(
    url,
    impersonate="chrome",
    timeout=20,
)

print("STATUS:", response.status_code)
print("CONTENT TYPE:", response.headers.get("content-type"))
print("LENGTH:", len(response.content))

if response.status_code == 200:
    data = response.json()

    events = data.get("events", [])

    print("EVENTS:", len(events))

    for event in events[:10]:
        home = event.get("homeTeam", {}).get("name")
        away = event.get("awayTeam", {}).get("name")

        print(
            event.get("id"),
            "|",
            home,
            "-",
            away,
        )
else:
    print(response.text[:1000])