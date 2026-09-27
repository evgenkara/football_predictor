"""Low-activity anonymous HTTP transport for BETON/Altenar."""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import random
import time

from pathlib import Path
from typing import Any, Callable

import requests

from .types import FetchResult, RequestRecord


logger = logging.getLogger(__name__)


def _is_connection_reset(exc: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ConnectionResetError) or getattr(current, "errno", None) == errno.ECONNRESET:
            return True
        if "connection reset" in str(current).casefold():
            return True
        current = current.__cause__ or current.__context__
    return False


class BetonClientError(RuntimeError):
    pass


class BetonRequestBudgetExceeded(BetonClientError):
    pass


class BetonAccessStopped(BetonClientError):
    pass


class BetonAltenarClient:
    BASE_URL = "https://sb2frontend-altenar2.biahosted.com"
    HARD_REQUEST_LIMIT = 5
    ACCESS_STOP_STATUSES = {403, 429}

    def __init__(
        self,
        *,
        request_budget: int = 2,
        cache_dir: str | Path = "cache/beton_altenar",
        cache_ttl_seconds: int = 600,
        timeout_seconds: float = 12.0,
        max_retries: int = 1,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        random_uniform: Callable[[float, float], float] = random.uniform,
        emit: Callable[[str], None] | None = None,
    ):
        if not 1 <= request_budget <= self.HARD_REQUEST_LIMIT:
            raise ValueError("BETON request budget must be between 1 and 5")
        if max_retries not in (0, 1):
            raise ValueError("BETON permits at most one retry")
        self.request_budget = request_budget
        self.cache_dir = Path(cache_dir)
        self.cache_ttl_seconds = cache_ttl_seconds
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self.session.headers.update({
            "User-Agent": "Magicscore research client/0 (read-only odds audit)",
            "Accept": "*/*",
            "Referer": "https://beton.ua/",
            "Origin": "https://beton.ua",
        })
        self.sleep = sleep
        self.random_uniform = random_uniform
        self.emit = emit or (lambda _message: None)
        self.request_count = 0
        self.cache_hits = 0
        self.stopped = False
        self.records: list[RequestRecord] = []
        self._last_request_finished_at: float | None = None

    def _cache_key(self, endpoint: str, params: dict[str, Any]) -> str:
        canonical = json.dumps(
            {"endpoint": endpoint, "params": params},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def _cache_path(self, endpoint: str, params: dict[str, Any]) -> Path:
        return self.cache_dir / f"{self._cache_key(endpoint, params)}.json"

    def _cache_get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any] | None:
        path = self._cache_path(endpoint, params)
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            age = time.time() - float(cached["cached_at"])
            payload = cached["payload"]
        except (OSError, ValueError, TypeError, KeyError, json.JSONDecodeError):
            return None
        return payload if age <= self.cache_ttl_seconds and isinstance(payload, dict) else None

    def _cache_set(self, endpoint: str, params: dict[str, Any], payload: dict[str, Any]) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self._cache_path(endpoint, params)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps({"cached_at": time.time(), "payload": payload}, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(path)

    def _pace(self) -> None:
        if self._last_request_finished_at is None:
            return
        delay = self.random_uniform(2.0, 5.0)
        self.emit(f"BETON safety pacing: waiting {delay:.2f}s")
        self.sleep(delay)

    def _reserve_request(self) -> int:
        if self.stopped:
            raise BetonAccessStopped(
                "BETON access protection response received. Stopping all further requests for safety."
            )
        if self.request_count >= self.request_budget:
            raise BetonRequestBudgetExceeded(
                f"BETON request budget exhausted ({self.request_count}/{self.request_budget})"
            )
        self._pace()
        self.request_count += 1
        return self.request_count

    def get_json(
        self,
        endpoint: str,
        params: dict[str, Any],
        *,
        endpoint_type: str,
        use_cache: bool = True,
    ) -> FetchResult:
        if self.stopped:
            raise BetonAccessStopped(
                "BETON access protection response received. Stopping all further requests for safety."
            )
        if use_cache:
            cached = self._cache_get(endpoint, params)
            if cached is not None:
                self.cache_hits += 1
                logger.info("beton_cache_hit endpoint_type=%s", endpoint_type)
                self.emit(f"CACHE HIT endpoint={endpoint_type}")
                return FetchResult(endpoint_type, cached, 200, True, 0.0)

        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            request_number = self._reserve_request()
            self.emit(f"beton_request_start request={request_number} endpoint={endpoint_type}")
            logger.info("beton_request_start request=%s endpoint_type=%s", request_number, endpoint_type)
            started = time.monotonic()
            try:
                response = self.session.get(url, params=params, timeout=self.timeout_seconds)
                elapsed = time.monotonic() - started
                self._last_request_finished_at = time.monotonic()
                retry_after = response.headers.get("Retry-After")
                self.records.append(RequestRecord(
                    request_number, endpoint_type, response.status_code, elapsed, retry_after
                ))
                self.emit(
                    f"BETON request {request_number} endpoint={endpoint_type} "
                    f"status={response.status_code} elapsed={elapsed:.2f}s"
                )
                if response.status_code in self.ACCESS_STOP_STATUSES:
                    self.stopped = True
                    message = (
                        "BETON access protection response received. "
                        "Stopping all further requests for safety."
                    )
                    if retry_after:
                        message += f" Retry-After: {retry_after}"
                    logger.warning(
                        "beton_access_stop status=%s retry_after=%s",
                        response.status_code,
                        retry_after,
                    )
                    raise BetonAccessStopped(message)
                if response.status_code >= 500:
                    last_error = BetonClientError(f"BETON HTTP {response.status_code}")
                    if attempt < self.max_retries and self.request_count < self.request_budget:
                        continue
                    raise last_error
                if response.status_code != 200:
                    raise BetonClientError(f"BETON HTTP {response.status_code}")
                try:
                    payload = response.json()
                except ValueError as exc:
                    raise BetonClientError("BETON returned invalid JSON") from exc
                if not isinstance(payload, dict):
                    raise BetonClientError("BETON returned an unexpected JSON shape")
                if use_cache:
                    self._cache_set(endpoint, params, payload)
                logger.info(
                    "beton_request_success request=%s endpoint_type=%s status=%s elapsed=%.3f",
                    request_number,
                    endpoint_type,
                    response.status_code,
                    elapsed,
                )
                return FetchResult(endpoint_type, payload, response.status_code, False, elapsed)
            except BetonAccessStopped:
                raise
            except (requests.Timeout, requests.ConnectionError) as exc:
                elapsed = time.monotonic() - started
                self._last_request_finished_at = time.monotonic()
                last_error = exc
                self.records.append(RequestRecord(
                    request_number, endpoint_type, None, elapsed, error=type(exc).__name__
                ))
                logger.warning(
                    "beton_request_error request=%s endpoint_type=%s error=%s",
                    request_number,
                    endpoint_type,
                    type(exc).__name__,
                )
                retryable = isinstance(exc, requests.Timeout) or _is_connection_reset(exc)
                if retryable and attempt < self.max_retries and self.request_count < self.request_budget:
                    continue
                raise BetonClientError(f"BETON network error: {type(exc).__name__}") from exc
            except requests.RequestException as exc:
                elapsed = time.monotonic() - started
                self._last_request_finished_at = time.monotonic()
                self.records.append(RequestRecord(
                    request_number, endpoint_type, None, elapsed, error=type(exc).__name__
                ))
                raise BetonClientError(f"BETON network error: {type(exc).__name__}") from exc
        raise BetonClientError(f"BETON request failed: {last_error}")
