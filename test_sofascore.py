import httpx
from datetime import date

url = (
    "https://api.sofascore.com/api/v1/"
    f"sport/football/scheduled-events/{date.today()}"
)

response = httpx.get(
    url,
    timeout=20,
    headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
    },
)

print("STATUS:", response.status_code)
print("CONTENT TYPE:", response.headers.get("content-type"))
print("LENGTH:", len(response.content))

if response.status_code == 200:
    data = response.json()

    print("EVENTS:", len(data.get("events", [])))

    for event in data.get("events", [])[:5]:
        print(
            event["id"],
            "|",
            event["homeTeam"]["name"],
            "-",
            event["awayTeam"]["name"],
        )
else:
    print(response.text[:1000])