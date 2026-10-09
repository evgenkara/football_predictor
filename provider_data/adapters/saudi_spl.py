import hashlib
import json
import re
import unicodedata
from datetime import datetime

import requests


API_BASE = "https://en.fantasy.spl.com.sa/api"

HEADERS = {
    "Accept": "application/json",
    "User-Agent": "magicscore-provider-data/1.0",
}


def normalize_name(value):
    value = str(value or "").lower()

    value = "".join(
        c
        for c in unicodedata.normalize("NFKD", value)
        if not unicodedata.combining(c)
    )

    value = re.sub(
        r"[^a-z0-9 ]+",
        " ",
        value,
    )

    weak = {
        "fc",
        "cf",
        "sc",
        "club",
        "al",
        "saudi",
    }

    return " ".join(
        token
        for token in value.split()
        if token not in weak
    )


def similarity(a, b):
    from difflib import SequenceMatcher

    a = normalize_name(a)
    b = normalize_name(b)

    if not a or not b:
        return 0.0

    if a == b:
        return 1.0

    return SequenceMatcher(
        None,
        a,
        b,
    ).ratio()


def parse_kickoff(value):
    if not value:
        return None

    return datetime.fromisoformat(
        value.replace(
            "Z",
            "+00:00",
        )
    )


def sha256(content):
    return hashlib.sha256(
        content
    ).hexdigest()


def clean_headers(response):
    allowed = {
        "content-type",
        "cache-control",
        "etag",
        "last-modified",
        "date",
        "age",
    }

    return {
        k.lower(): v
        for k, v in response.headers.items()
        if k.lower() in allowed
    }


class SaudiSplClient:
    def __init__(self, timeout=30):
        self.timeout = timeout

    def get(self, endpoint):
        url = (
            API_BASE.rstrip("/")
            + "/"
            + endpoint.lstrip("/")
        )

        response = requests.get(
            url,
            headers=HEADERS,
            timeout=self.timeout,
        )

        response.raise_for_status()

        return response

    def bootstrap(self):
        return self.get(
            "bootstrap-static/"
        )

    def fixtures(self):
        return self.get(
            "fixtures/"
        )

    def event_live(self, gameweek):
        return self.get(
            f"event/{int(gameweek)}/live/"
        )

    def element_summary(self, player_id):
        return self.get(
            f"element-summary/{int(player_id)}/"
        )

    @staticmethod
    def json(response):
        return json.loads(
            response.content.decode(
                "utf-8"
            )
        )
