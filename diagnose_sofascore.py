from curl_cffi import requests


BASE_URL = "https://api.sofascore.com/api/v1"

ENDPOINTS = [
    "/config/popular-entities/US",
    "/sport/football/unique-tournaments",
    "/team/2829",
    "/event/11352523",
]


session = requests.Session(
    impersonate="chrome"
)

for endpoint in ENDPOINTS:
    url = BASE_URL + endpoint

    try:
        response = session.get(
            url,
            timeout=20,
        )

        print("=" * 70)
        print("URL:", url)
        print("STATUS:", response.status_code)
        print("CONTENT TYPE:", response.headers.get("content-type"))
        print("LENGTH:", len(response.content))

        if response.status_code == 200:
            data = response.json()
            print("JSON:", type(data).__name__)
            print("KEYS:", list(data.keys())[:20])
        else:
            print("BODY:", response.text[:300])

    except Exception as exc:
        print("ERROR:", repr(exc))