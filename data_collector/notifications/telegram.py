"""Small Telegram transport; failures must not stop collection pipelines."""
import logging
import os
from io import BytesIO

import httpx
from dotenv import load_dotenv

load_dotenv(".env")
logger = logging.getLogger(__name__)


class _TokenFilter(logging.Filter):
    def __init__(self, token):
        super().__init__()
        self.token = token

    def filter(self, record):
        record.msg = record.getMessage().replace(self.token, "[REDACTED]")
        record.args = ()
        return True


class TelegramError(Exception):
    """Sanitized transport error, never containing a token or response body."""


class TelegramUnreachableError(TelegramError):
    """Telegram explicitly refused a private chat with this customer."""


class TelegramNotifier:
    BASE_URL = "https://api.telegram.org/bot"

    def __init__(self, token=None, chat_id=None, timeout=20, allowed_user_ids=None):
        self.token = token or os.getenv("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.getenv("TELEGRAM_CHAT_ID")
        self.timeout = timeout
        # httpx logs request URLs at INFO; httpcore can include them at DEBUG.
        if self.token:
            for name in ("httpx", "httpcore.connection", "httpcore.http11",
                         "httpcore.http2", "httpcore.proxy", "httpcore.socks"):
                transport_logger = logging.getLogger(name)
                if not any(isinstance(f, _TokenFilter) and f.token == self.token
                           for f in transport_logger.filters):
                    transport_logger.addFilter(_TokenFilter(self.token))
        if allowed_user_ids is None:
            allowed_user_ids = os.getenv("TELEGRAM_ALLOWED_USER_IDS", "")
        if isinstance(allowed_user_ids, str):
            allowed_user_ids = allowed_user_ids.split(",")
        # Invalid entries cannot broaden authorization.
        self.allowed_user_ids = {
            str(value).strip() for value in allowed_user_ids
            if str(value).strip().isascii() and str(value).strip().isdigit()
            and len(str(value).strip()) <= 20 and int(str(value).strip()) > 0
        }

    @property
    def enabled(self):
        return bool(self.token and self.chat_id)

    def is_authorized(self, user_id, chat_id=None):
        return (
            type(user_id) is int and type(chat_id) is int
            and str(user_id) in self.allowed_user_ids
            and self.chat_id is not None and str(chat_id) == str(self.chat_id)
        )

    def _request(self, method, **kwargs):
        try:
            response = httpx.post(
                f"{self.BASE_URL}{self.token}/{method}",
                **kwargs,
            )
            if response.status_code == 403:
                try:
                    error = response.json()
                except ValueError:
                    error = {}
                description = str(error.get("description", "")).lower()
                if error.get("error_code") == 403 and any(reason in description for reason in (
                    "bot was blocked by the user", "user is deactivated",
                    "bot can't initiate conversation with a user",
                )):
                    raise TelegramUnreachableError("Telegram recipient unavailable")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("ok") is not True:
                raise ValueError("Invalid Telegram response")
            return data.get("result")
        except TelegramUnreachableError:
            raise
        except Exception:
            # HTTP exceptions may contain the bot token in the URL.
            raise TelegramError("Telegram request failed") from None

    def send(self, text):
        if not self.enabled:
            return False
        try:
            # Telegram limits messages to 4096 characters (UTF-16 units).
            value = str(text)
            for start in range(0, max(1, len(value)), 2000):
                self._request("sendMessage", json={
                    "chat_id": self.chat_id, "text": value[start:start + 2000],
                    "disable_web_page_preview": True,
                }, timeout=self.timeout)
            return True
        except TelegramError:
            logger.warning("Telegram notification failed")
            return False

    def send_photo(self, path, caption=None):
        if not self.enabled:
            return False
        try:
            with open(path, "rb") as photo:
                self._request("sendPhoto", data={
                    "chat_id": self.chat_id, "caption": caption or "",
                }, files={"photo": ("screen.png", photo, "image/png")}, timeout=self.timeout)
            return True
        except (OSError, TelegramError):
            logger.warning("Telegram photo delivery failed")
            return False

    def send_buttons(self, text, buttons):
        if not self.enabled:
            return False
        try:
            self._request("sendMessage", json={
                "chat_id": self.chat_id,
                "text": text,
                "reply_markup": {"inline_keyboard": buttons},
            }, timeout=self.timeout)
            return True
        except TelegramError:
            logger.warning("Telegram button delivery failed")
            return False

    def answer_callback(self, callback_id):
        if not self.enabled:
            return False
        try:
            self._request("answerCallbackQuery", json={
                "callback_query_id": callback_id,
            }, timeout=self.timeout)
            return True
        except TelegramError:
            logger.warning("Telegram callback acknowledgement failed")
            return False

    def send_document(self, filename, content, caption=""):
        if not self.enabled:
            return False
        try:
            document = BytesIO(content.encode("utf-8"))
            self._request("sendDocument", data={
                "chat_id": self.chat_id, "caption": caption,
            }, files={"document": (filename, document, "text/plain; charset=utf-8")},
                timeout=self.timeout)
            return True
        except TelegramError:
            logger.warning("Telegram audit document delivery failed")
            return False

    def get_updates(self, offset=None, timeout=30):
        payload = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        result = self._request("getUpdates", json=payload, timeout=httpx.Timeout(timeout + 10, connect=5))
        if not isinstance(result, list):
            raise TelegramError("Invalid Telegram updates")
        return result

    def set_commands(self, commands, *, scope=None, language_code=None):
        payload = {
            "commands": [
                {"command": command, "description": description}
                for command, description in commands
            ],
        }
        if scope is not None:
            payload["scope"] = scope
        if language_code is not None:
            payload["language_code"] = language_code
        result = self._request("setMyCommands", json=payload, timeout=self.timeout)
        if result is not True:
            raise TelegramError("Telegram command registration failed")
