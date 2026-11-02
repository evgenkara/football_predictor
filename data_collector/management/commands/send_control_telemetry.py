from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from data_collector.services.control_telemetry import build_control_envelope
from web.services.control_telemetry import validate_envelope


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_envelope(*, url, secret, body, timeout):
    timestamp = str(int(time.time()))
    signature = "sha256=" + hmac.new(
        secret.encode("utf-8"), timestamp.encode("ascii") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "X-Magicscore-Timestamp": timestamp,
            "X-Magicscore-Signature": signature,
            "User-Agent": "magicscore-control-agent/1",
        },
    )
    return urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout)


class Command(BaseCommand):
    help = "Build a bounded read-only Control Center heartbeat; send only with --send."

    def add_arguments(self, parser):
        parser.add_argument("--send", action="store_true", help="POST the snapshot; default is dry-run")
        parser.add_argument("--url", default=settings.MAGICSCORE_CONTROL_INGEST_URL)
        parser.add_argument("--timeout", type=float, default=5.0)

    def handle(self, *args, **options):
        root = Path(settings.BASE_DIR)
        envelope = build_control_envelope(project_root=root)
        validate_envelope(envelope)
        body = json.dumps(
            envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")

        if not options["send"]:
            self.stdout.write(json.dumps(envelope, ensure_ascii=False, sort_keys=True, indent=2))
            self.stdout.write(self.style.SUCCESS(f"DRY RUN: {len(body)} bytes; HTTP=0"))
            return

        url = options["url"]
        secret = settings.MAGICSCORE_CONTROL_INGEST_SECRET
        if urlparse(url).scheme != "https" or not urlparse(url).netloc:
            raise CommandError("A valid HTTPS --url is required")
        if not secret or len(secret.encode("utf-8")) < 32:
            raise CommandError("MAGICSCORE_CONTROL_INGEST_SECRET must be at least 32 bytes")
        timeout = options["timeout"]
        if not 0 < timeout <= 30:
            raise CommandError("--timeout must be greater than 0 and at most 30 seconds")
        try:
            with send_envelope(url=url, secret=secret, body=body, timeout=timeout) as response:
                if response.status != 202:
                    raise CommandError(f"Control endpoint returned HTTP {response.status}")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CommandError("Control heartbeat delivery failed") from exc
        self.stdout.write(self.style.SUCCESS(f"SENT: {len(body)} bytes; HTTP=202"))
