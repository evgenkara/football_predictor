"""High-level prematch provider operations for BETON/Altenar."""

from __future__ import annotations

from datetime import date, datetime, time as datetime_time, timedelta, timezone
from zoneinfo import ZoneInfo

from .client import BetonAltenarClient
from .parser import BetonAltenarParser
from .types import FetchResult, ParseResult


class BetonAltenarOddsProvider:
    ENDPOINT = "/api/widget/GetCouponEvents"
    DEFAULT_CULTURE = "uk-UA"
    COMMON_PARAMS = {
        "integration": "beton",
        "deviceType": 1,
        "numFormat": "en-GB",
        "countryCode": "UA",
        "eventCount": 0,
        "sportId": 66,
    }

    def __init__(
        self,
        client: BetonAltenarClient,
        *,
        timezone_name: str = "Europe/Kyiv",
        culture: str = DEFAULT_CULTURE,
        parser: BetonAltenarParser | None = None,
    ):
        culture = culture.strip()
        if not culture:
            raise ValueError("Altenar culture must not be empty")
        self.client = client
        self.zone = ZoneInfo(timezone_name)
        self.culture = culture
        self.parser = parser or BetonAltenarParser()

    def _timezone_offset(self, target_date: date) -> int:
        local_midnight = datetime.combine(target_date, datetime_time.min, tzinfo=self.zone)
        offset = local_midnight.utcoffset()
        if offset is None:
            raise ValueError(f"Cannot determine UTC offset for {target_date}")
        # Altenar uses the browser Date.getTimezoneOffset convention.
        return -int(offset.total_seconds() // 60)

    def _params(self, coupon_type: int, target_date: date) -> dict:
        return {
            **self.COMMON_PARAMS,
            "culture": self.culture,
            "timezoneOffset": self._timezone_offset(target_date),
            "couponType": coupon_type,
        }

    def coupon_params(self, coupon_type: int, target_date: date) -> dict:
        """Return request parameters for a prematch coupon."""
        return self._params(coupon_type, target_date)

    def fetch_today(self, *, use_cache: bool = True) -> FetchResult:
        today = datetime.now(self.zone).date()
        return self.client.get_json(
            self.ENDPOINT,
            self._params(1, today),
            endpoint_type="today",
            use_cache=use_cache,
        )

    def fetch_tomorrow(self, *, use_cache: bool = True) -> FetchResult:
        tomorrow = datetime.now(self.zone).date() + timedelta(days=1)
        return self.client.get_json(
            self.ENDPOINT,
            self._params(2, tomorrow),
            endpoint_type="tomorrow",
            use_cache=use_cache,
        )

    def date_params(self, target_date: date) -> dict:
        local_midnight = datetime.combine(target_date, datetime_time.min, tzinfo=self.zone)
        utc_midnight = local_midnight.astimezone(timezone.utc)
        start_date = utc_midnight.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return {**self._params(3, target_date), "startDate": start_date}

    def fetch_date(self, target_date: date, *, use_cache: bool = True) -> FetchResult:
        return self.client.get_json(
            self.ENDPOINT,
            self.date_params(target_date),
            endpoint_type=f"date:{target_date.isoformat()}",
            use_cache=use_cache,
        )

    def normalize_response(self, payload: dict) -> ParseResult:
        return self.parser.normalize_response(payload)
