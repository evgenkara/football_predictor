import hashlib
import json
import time
from pathlib import Path


class FileCache:
    def __init__(self, cache_dir="cache/sofascore"):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, url: str) -> Path:
        key = hashlib.sha256(url.encode()).hexdigest()
        return self.cache_dir / f"{key}.json"

    def get(self, url: str):
        path = self._path(url)

        if not path.exists():
            return None

        try:
            with path.open("r", encoding="utf-8") as file:
                payload = json.load(file)

            return payload["data"]

        except (json.JSONDecodeError, KeyError):
            return None

    def set(self, url: str, data: dict):
        path = self._path(url)

        payload = {
            "timestamp": time.time(),
            "data": data,
        }

        with path.open("w", encoding="utf-8") as file:
            json.dump(
                payload,
                file,
                ensure_ascii=False,
            )