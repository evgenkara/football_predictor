import os

import requests

from dotenv import load_dotenv


load_dotenv(".env")


class TelegramNotifier:

    BASE_URL = (
        "https://api.telegram.org/bot"
    )

    def __init__(
        self,
        token=None,
        chat_id=None,
        timeout=20,
    ):

        self.token = (
            token
            or os.getenv(
                "TELEGRAM_BOT_TOKEN"
            )
        )

        self.chat_id = (
            chat_id
            or os.getenv(
                "TELEGRAM_CHAT_ID"
            )
        )

        self.timeout = timeout

    @property
    def enabled(self):

        return bool(
            self.token
            and self.chat_id
        )

    def send(
        self,
        text,
    ):

        if not self.enabled:
            return False

        url = (
            f"{self.BASE_URL}"
            f"{self.token}/sendMessage"
        )

        try:

            response = requests.post(
                url,
                json={
                    "chat_id":
                        self.chat_id,

                    "text":
                        str(text),

                    "disable_web_page_preview":
                        True,
                },
                timeout=self.timeout,
            )

            response.raise_for_status()

            data = (
                response.json()
            )

            return bool(
                data.get("ok")
            )

        except Exception as exc:

            # Telegram must NEVER stop
            # the football pipeline.

            print(
                "Telegram notification "
                f"failed: "
                f"{type(exc).__name__}: "
                f"{exc}"
            )

            return False
