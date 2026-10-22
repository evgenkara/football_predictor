#!/usr/bin/env python3
"""Temporary Paddle Sandbox webhook-only relay for local Django development.

Use cloudflared ONLY against port 8765, never against Django's debug server.
The relay forwards a bounded POST to the fixed local webhook endpoint, exposes
no application routes, and deliberately discards Django response bodies.
Stop the relay and tunnel when sandbox testing is finished.
"""
from __future__ import annotations

import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PUBLIC_HOST = "127.0.0.1"
PUBLIC_PORT = 8765
DJANGO_HOST = "127.0.0.1"
DJANGO_PORT = 8000
WEBHOOK_PATH = "/billing/paddle/webhook/"
MAX_BODY = 262144


class WebhookRelay(BaseHTTPRequestHandler):
    server_version = "MagicscoreSandboxWebhookRelay/1"
    sys_version = ""

    def _empty(self, status: int):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_GET(self):
        self._empty(404)

    def do_HEAD(self):
        self._empty(404)

    def do_PUT(self):
        self._empty(405)

    def do_DELETE(self):
        self._empty(405)

    def do_POST(self):
        if self.path != WEBHOOK_PATH:
            self._empty(404)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._empty(400)
            return
        if not 0 < length <= MAX_BODY:
            self._empty(413)
            return
        signature = self.headers.get("Paddle-Signature", "")
        if not signature or len(signature) > 4096:
            self._empty(401)
            return
        body = self.rfile.read(length)
        if len(body) != length:
            self._empty(400)
            return
        conn = http.client.HTTPConnection(DJANGO_HOST, DJANGO_PORT, timeout=15)
        try:
            conn.request(
                "POST", WEBHOOK_PATH, body=body,
                headers={
                    "Paddle-Signature": signature,
                    "Content-Type": "application/json",
                    "Host": f"{DJANGO_HOST}:{DJANGO_PORT}",
                },
            )
            response = conn.getresponse()
            response.read()
            # Never reflect Django DEBUG error pages, stack traces, or headers.
            self._empty(response.status)
        except (OSError, http.client.HTTPException):
            self._empty(502)
        finally:
            conn.close()

    def log_message(self, format_string, *args):
        # No webhook bodies, credentials or customer data in console logs.
        super().log_message(format_string, *args)


if __name__ == "__main__":
    print(
        f"Paddle Sandbox webhook relay listening on "
        f"http://{PUBLIC_HOST}:{PUBLIC_PORT}{WEBHOOK_PATH} "
        f"(Django upstream {DJANGO_HOST}:{DJANGO_PORT})",
        flush=True,
    )
    ThreadingHTTPServer((PUBLIC_HOST, PUBLIC_PORT), WebhookRelay).serve_forever()
