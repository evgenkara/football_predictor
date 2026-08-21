from curl_cffi import requests


BASE_URL = "https://api.sofascore.com/api/v1"
EVENT_ID = 14083238

ENDPOINTS = [
    f"/event/{EVENT_ID}",
    f"/event/{EVENT_ID}/statistics",
    f"/event/{EVENT_ID}/lineups",
    f"/event/{EVENT_ID}/incidents",
]


session = requests.Session(
    impersonate="chrome"
)

for endpoint in ENDPOINTS:
    url = BASE_URL + endpoint

    response = session.get(
        url,
        timeout=20,
    )

    print("=" * 80)
    print("URL:", url)
    print("STATUS:", response.status_code)
    print("LENGTH:", len(response.content))

    if response.status_code != 200:
        print("BODY:", response.text[:500])
        continue

    data = response.json()

    print("KEYS:", list(data.keys()))

    if endpoint.endswith("/statistics"):
        print(
            "STATISTICS PERIODS:",
            [
                item.get("period")
                for item in data.get("statistics", [])
            ]
        )

    elif endpoint.endswith("/lineups"):
        print(
            "LINEUPS KEYS:",
            list(data.keys())
        )

        for side in ["home", "away"]:
            lineup = data.get(side)

            if lineup:
                print(
                    side.upper(),
                    "PLAYERS:",
                    len(lineup.get("players", []))
                )

    elif endpoint.endswith("/incidents"):
        incidents = data.get("incidents", [])

        print("INCIDENTS:", len(incidents))

        for incident in incidents[:10]:
            print(
                incident.get("incidentType"),
                incident.get("incidentClass"),
                incident.get("time"),
            )

    else:
        event = data.get("event", {})

        print(
            "MATCH:",
            event.get("homeTeam", {}).get("name"),
            "-",
            event.get("awayTeam", {}).get("name"),
        )

        print(
            "STATUS:",
            event.get("status", {}).get("type"),
        )

        print(
            "HOME SCORE:",
            event.get("homeScore"),
        )

        print(
            "AWAY SCORE:",
            event.get("awayScore"),
        )