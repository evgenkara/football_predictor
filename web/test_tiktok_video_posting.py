from __future__ import annotations

import tempfile
from pathlib import Path

import httpx
from cryptography.fernet import Fernet

from django.test import (
    TestCase,
    override_settings,
)
from django.utils import timezone
from datetime import timedelta

from web.models import TikTokAccountCredential
from web.services.tiktok_video_posting import (
    TIKTOK_STATUS_URL,
    TIKTOK_VIDEO_INIT_URL,
    build_video_upload_plan,
    fetch_publish_status,
    initialize_video_post,
    upload_video_file,
)


TEST_KEY = Fernet.generate_key().decode(
    "ascii"
)


TEST_SETTINGS = {
    "TIKTOK_ENVIRONMENT": "sandbox",
    "TIKTOK_CLIENT_KEY": "client-key",
    "TIKTOK_CLIENT_SECRET": "client-secret",
    "TIKTOK_ACCOUNT_SCOPES": [
        "video.publish",
    ],
    "TIKTOK_TOKEN_ENCRYPTION_KEYS": [
        TEST_KEY,
    ],
}


def creator_payload():
    return {
        "data": {
            "creator_username":
                "magicscorepro",
            "creator_nickname":
                "Magicscore",
            "creator_avatar_url":
                "https://example.test/a.jpg",
            "privacy_level_options": [
                "PUBLIC_TO_EVERYONE",
                "SELF_ONLY",
            ],
            "comment_disabled": False,
            "duet_disabled": False,
            "stitch_disabled": False,
            "max_video_post_duration_sec":
                3600,
        },
        "error": {
            "code": "ok",
            "message": "",
            "log_id": "creator-log",
        },
    }


@override_settings(**TEST_SETTINGS)
class TikTokVideoPostingTests(TestCase):
    integration_key = (
        "magicscore-primary-sandbox"
    )

    def setUp(self):
        now = timezone.now()

        credential = TikTokAccountCredential(
            integration_key=(
                self.integration_key
            ),
            open_id="open-id",
            scope=(
                "user.info.basic,"
                "video.publish"
            ),
            token_type="Bearer",
            access_token_expires_at=(
                now + timedelta(hours=1)
            ),
            refresh_token_expires_at=(
                now + timedelta(days=300)
            ),
            authorized_at=now,
        )

        credential.set_access_token(
            "access-token"
        )

        credential.set_refresh_token(
            "refresh-token"
        )

        credential.save()

    def make_video(
        self,
        size: int,
    ) -> Path:
        handle = tempfile.NamedTemporaryFile(
            suffix=".mp4",
            delete=False,
        )

        handle.write(b"x" * size)
        handle.close()

        self.addCleanup(
            lambda: Path(handle.name).unlink(
                missing_ok=True
            )
        )

        return Path(handle.name)

    def test_small_video_uses_one_chunk(self):
        video = self.make_video(1024)

        plan = build_video_upload_plan(
            video
        )

        self.assertEqual(
            plan.video_size,
            1024,
        )

        self.assertEqual(
            plan.chunk_size,
            1024,
        )

        self.assertEqual(
            plan.total_chunk_count,
            1,
        )

        self.assertEqual(
            plan.mime_type,
            "video/mp4",
        )

    def test_initialize_self_only_post(self):
        video = self.make_video(1024)

        requests = []

        def handler(request):
            requests.append(request)

            url = str(request.url)

            if url.endswith(
                "/creator_info/query/"
            ):
                return httpx.Response(
                    200,
                    json=creator_payload(),
                )

            if url == TIKTOK_VIDEO_INIT_URL:
                body = request.read()

                self.assertIn(
                    b'"privacy_level":"SELF_ONLY"',
                    body,
                )

                self.assertIn(
                    b'"source":"FILE_UPLOAD"',
                    body,
                )

                self.assertIn(
                    b'"disable_comment":true',
                    body,
                )

                self.assertIn(
                    b'"disable_duet":true',
                    body,
                )

                self.assertIn(
                    b'"disable_stitch":true',
                    body,
                )

                self.assertIn(
                    b'"brand_content_toggle":false',
                    body,
                )

                self.assertIn(
                    b'"brand_organic_toggle":false',
                    body,
                )

                return httpx.Response(
                    200,
                    json={
                        "data": {
                            "publish_id":
                                "publish-1",
                            "upload_url":
                                (
                                    "https://"
                                    "open-upload."
                                    "tiktokapis.com/"
                                    "video/?token=x"
                                ),
                        },
                        "error": {
                            "code": "ok",
                            "message": "",
                            "log_id":
                                "init-log",
                        },
                    },
                )

            raise AssertionError(
                f"Unexpected URL: {url}"
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            result = initialize_video_post(
                video_path=video,
                title=(
                    "Magicscore test "
                    "#football"
                ),
                privacy_level="SELF_ONLY",
                integration_key=(
                    self.integration_key
                ),
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            result.publish_id,
            "publish-1",
        )

        self.assertEqual(
            len(requests),
            2,
        )

    def test_upload_whole_video(self):
        video = self.make_video(1024)

        plan = build_video_upload_plan(
            video
        )

        seen = {}

        def handler(request):
            seen["method"] = (
                request.method
            )

            seen["range"] = (
                request.headers[
                    "Content-Range"
                ]
            )

            seen["length"] = (
                request.headers[
                    "Content-Length"
                ]
            )

            seen["content"] = (
                request.read()
            )

            return httpx.Response(
                201
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            upload_video_file(
                video_path=video,
                upload_url=(
                    "https://open-upload."
                    "tiktokapis.com/"
                    "video/?token=x"
                ),
                upload_plan=plan,
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            seen["method"],
            "PUT",
        )

        self.assertEqual(
            seen["range"],
            "bytes 0-1023/1024",
        )

        self.assertEqual(
            seen["length"],
            "1024",
        )

        self.assertEqual(
            len(seen["content"]),
            1024,
        )

    def test_fetch_publish_status(self):
        def handler(request):
            self.assertEqual(
                str(request.url),
                TIKTOK_STATUS_URL,
            )

            return httpx.Response(
                200,
                json={
                    "data": {
                        "status":
                            "PUBLISH_COMPLETE",
                        "fail_reason": "",
                        "publicaly_available_post_id":
                            [],
                        "uploaded_bytes":
                            1024,
                    },
                    "error": {
                        "code": "ok",
                        "message": "",
                        "log_id":
                            "status-log",
                    },
                },
            )

        client = httpx.Client(
            transport=httpx.MockTransport(
                handler
            )
        )

        try:
            result = fetch_publish_status(
                publish_id="publish-1",
                integration_key=(
                    self.integration_key
                ),
                client=client,
            )
        finally:
            client.close()

        self.assertEqual(
            result.status,
            "PUBLISH_COMPLETE",
        )

        self.assertEqual(
            result.uploaded_bytes,
            1024,
        )
