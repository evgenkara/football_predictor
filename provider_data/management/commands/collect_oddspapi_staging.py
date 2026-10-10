from __future__ import annotations

import fcntl
import hashlib
import json
import os
from datetime import timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from provider_data.models import Provider
from provider_data.services.oddspapi_quota import (
    OddsPapiQuotaCoordinator,
    OddsPapiQuotaDuplicate,
)
from provider_data.services.quota import QuotaDenied


BASE_URL = "https://api.oddspapi.io/v4"
SAFE_HEADERS = {
    "content-type", "content-length", "date", "retry-after",
    "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset",
    "ratelimit-limit", "ratelimit-remaining", "ratelimit-reset",
}


def atomic_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True, default=str) + "\n", encoding="utf-8")
    os.replace(temporary, path)


class Command(BaseCommand):
    help = "Collect a bounded OddsPapi fixture board into staging RAW only."

    def add_arguments(self, parser):
        parser.add_argument("--output-root", required=True, type=Path)
        parser.add_argument("--max-requests", type=int, default=5)
        parser.add_argument("--max-raw-bytes", type=int, default=10 * 1024 * 1024)
        parser.add_argument("--timeout", type=float, default=30.0)
        parser.add_argument("--execute", action="store_true")

    def handle(self, *args, **options):
        if not options["execute"]:
            raise CommandError("--execute is required")
        if not 1 <= options["max_requests"] <= 5:
            raise CommandError("--max-requests must be in 1..5")
        api_key = os.environ.get("ODDSPAPI_API_KEY", "").strip()
        if not api_key:
            raise CommandError("ODDSPAPI_API_KEY is missing")
        output = options["output_root"].resolve() / "oddspapi"
        output.mkdir(parents=True, exist_ok=True)
        with (output / ".collector.lock").open("a+", encoding="utf-8") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise CommandError("another OddsPapi staging collector holds the lock") from exc
            self._run(output, api_key, options)

    def _run(self, output: Path, api_key: str, options) -> None:
        checkpoint_path = output / "checkpoint.json"
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8")) if checkpoint_path.exists() else {
            "schema_version": 1, "requests_used": 0, "completed": [],
        }
        if int(checkpoint.get("requests_used", 0)) >= options["max_requests"]:
            raise CommandError("oddspapi_canary_limit_reached")
        provider = Provider.objects.get(slug="oddspapi", is_enabled=True)
        quota = OddsPapiQuotaCoordinator(provider)
        now = timezone.now()
        try:
            decision = quota.inspect(now=now)
        except QuotaDenied as exc:
            raise CommandError(exc.reason) from exc
        if not decision.allowed or decision.remaining_units is None or decision.reset_at is None:
            raise CommandError("oddspapi_quota_not_confirmed_before_http")
        path = "/fixtures"
        request_params = {
            "sportId": 10,
            "from": now.date().isoformat(),
            "to": (now + timedelta(days=1)).date().isoformat(),
            "bookmakers": "1xbet",
            "language": "en",
        }
        try:
            receipt = quota.reserve(path, params=request_params, source="autonomous_staging_v1", now=now)
        except OddsPapiQuotaDuplicate as exc:
            checkpoint["duplicate_reservation_id"] = exc.reservation.pk
            atomic_json(checkpoint_path, checkpoint)
            self.stdout.write("duplicate request skipped before HTTP")
            return
        params = {**request_params, "apiKey": api_key}
        status = None
        body = b""
        headers = {}
        error = ""
        try:
            request = Request(f"{BASE_URL}{path}?{urlencode(params)}", headers={"Accept": "application/json"})
            with urlopen(request, timeout=options["timeout"]) as response:
                status = int(response.status)
                body = response.read(options["max_raw_bytes"] + 1)
                headers = {str(k).lower(): str(v) for k, v in response.headers.items() if str(k).lower() in SAFE_HEADERS}
        except HTTPError as exc:
            status = int(exc.code)
            body = exc.read(options["max_raw_bytes"] + 1)
            headers = {str(k).lower(): str(v) for k, v in exc.headers.items() if str(k).lower() in SAFE_HEADERS}
            error = f"HTTP_{status}"
        except (URLError, TimeoutError, OSError) as exc:
            error = type(exc).__name__
        if len(body) > options["max_raw_bytes"]:
            body = body[:options["max_raw_bytes"]]
            error = "raw_byte_limit_exceeded"
        quota.record_response(receipt, status=status, headers=headers, size=len(body), error=error)
        digest = hashlib.sha256(body).hexdigest()
        raw_rel = Path("raw") / now.date().isoformat() / f"fixtures_{digest[:16]}.json"
        raw_path = output / raw_rel
        raw_path.parent.mkdir(parents=True, exist_ok=True)
        if not raw_path.exists():
            raw_path.write_bytes(body)
        record = {
            "provider": "oddspapi", "attempted_at": now.isoformat(),
            "path": path, "params": request_params,
            "http_status": status, "response_headers": headers, "error": error,
            "payload_size_bytes": len(body), "content_sha256": digest,
            "raw_path": str(raw_rel), "quota_reservation_id": receipt.reservation.pk,
            "quota_remaining_before_http": decision.remaining_units,
            "quota_reset_before_http": decision.reset_at.isoformat(),
            "raw_only": True, "normalized": False, "production_admitted": False,
        }
        atomic_json(raw_path.with_suffix(".json.meta.json"), record)
        checkpoint["requests_used"] = int(checkpoint.get("requests_used", 0)) + 1
        checkpoint["completed"] = sorted(set(checkpoint.get("completed", [])) | {receipt.reservation.idempotency_key})
        checkpoint["last_record"] = record
        atomic_json(checkpoint_path, checkpoint)
        self.stdout.write(json.dumps(record, sort_keys=True, default=str))
