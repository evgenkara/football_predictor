from curl_cffi import requests


BASE_URL = "https://api.sofascore.com/api/v1"

session = requests.Session(
    impersonate="chrome"
)

ENDPOINTS = [
    "/team/2829",
    "/team/2829/events/last/0",
    "/team/2829/events/next/0",
]

for endpoint in ENDPOINTS:
    url = BASE_URL + endpoint

    response = session.get(
        url,
        timeout=20,
    )

    print("=" * 70)
    print("URL:", url)
    print("STATUS:", response.status_code)
    print("LENGTH:", len(response.content))

    if response.status_code == 200:
        data = response.json()

        print("KEYS:", list(data.keys()))

        if "events" in data:
            print("EVENTS:", len(data["events"]))

            for event in data["events"][:5]:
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
            print("DATA:", data)

    else:
        print("BODY:", response.text[:500])