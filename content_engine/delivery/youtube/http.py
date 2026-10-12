"""Single-attempt stdlib HTTPS upload; no redirects, retries, proxies or logging."""
import http.client
import json
import math
import ssl
import time
from urllib.parse import urlsplit

from .client import YouTubeUploadSession, YouTubeVideo
from .errors import Phase, YouTubeFailure, YouTubeConfigurationError

UPLOAD_HOST = "www.googleapis.com"
UPLOAD_PATH = "/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status"
MAX_RESPONSE_BYTES = 65536


class YouTubeHTTPTransport:
    def __init__(self, *, timeout_seconds, connection_factory=http.client.HTTPSConnection,
                 clock=time.time):
        from .errors import map_failure
        if (type(timeout_seconds) not in (int, float) or not math.isfinite(timeout_seconds)
                or timeout_seconds <= 0):
            raise map_failure(YouTubeFailure(Phase.SESSION, configuration=True))
        self._timeout = timeout_seconds
        self._connection_factory = connection_factory
        self._clock = clock
        self._sessions = {}

    def start_session(self, request, token):
        return self._execute(Phase.SESSION, request, token)

    def upload(self, session, request, token):
        # Single-use, transport-owned, tied to the exact metadata and bytes.
        if (not isinstance(session, YouTubeUploadSession)
                or self._sessions.pop(id(session), None) is not session
                or session.owner is not self or session.fingerprint != request.fingerprint()):
            return YouTubeFailure(Phase.UPLOAD)
        return self._execute(Phase.UPLOAD, request, token, session)

    def _execute(self, phase, request, token, session=None):
        connection = None
        submitted = False
        status = None
        try:
            token.validate(self._clock())
            body = request.metadata_bytes() if phase == Phase.SESSION else request.video_bytes
            path = UPLOAD_PATH if phase == Phase.SESSION else (
                urlsplit(session.url).path + "?" + urlsplit(session.url).query)
            headers = {"Authorization": "Bearer " + token.value,
                       "Accept": "application/json", "Content-Length": str(len(body)),
                       "Content-Type": "application/json; charset=UTF-8" if phase == Phase.SESSION else "video/mp4"}
            if phase == Phase.SESSION:
                headers.update({"X-Upload-Content-Length": str(len(request.video_bytes)),
                                "X-Upload-Content-Type": "video/mp4"})
            connection = self._connection_factory(UPLOAD_HOST, timeout=self._timeout,
                                                  context=ssl.create_default_context())
            connection.set_debuglevel(0)
            connection.connect()  # Connection failure proves MP4 was not submitted.
            submitted = True
            connection.request("POST" if phase == Phase.SESSION else "PUT", path,
                               body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            length = response.getheader("Content-Length")
            if length is not None and (not length.isascii() or not length.isdigit()
                                       or len(length) > 10 or int(length) > MAX_RESPONSE_BYTES):
                raise ValueError("Invalid response length")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES or length is not None and int(length) != len(raw):
                raise ValueError("Invalid response length")
            if phase == Phase.SESSION and status in (200, 201):
                # No response body is authoritative for session creation.
                locations = [v for k, v in response.getheaders() if k.lower() == "location"]
                if len(locations) != 1:
                    raise ValueError("Missing or duplicate session location")
                result = YouTubeUploadSession(locations[0], request.fingerprint(), self)
                self._sessions[id(result)] = result
                return result
            content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                raise ValueError("Invalid response type")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("Invalid response shape")
            if status in (200, 201) and "error" not in payload and phase == Phase.UPLOAD:
                return YouTubeVideo(payload.get("id"))
            # Only a structured deterministic rejection permits retry classification.
            error = payload.get("error")
            rejected = (400 <= status < 500 and status != 408 and "id" not in payload
                        and isinstance(error, dict) and type(error.get("code")) is int
                        and error["code"] == status)
            return YouTubeFailure(phase, status,
                                  ambiguous=phase == Phase.UPLOAD and not rejected)
        except YouTubeConfigurationError:
            failure = YouTubeFailure(phase, status, configuration=True,
                                     ambiguous=phase == Phase.UPLOAD and submitted)
        except (OSError, http.client.HTTPException):
            failure = YouTubeFailure(phase, status, network=True,
                                     ambiguous=phase == Phase.UPLOAD and submitted)
        except Exception:
            failure = YouTubeFailure(phase, status, ambiguous=phase == Phase.UPLOAD and submitted)
        finally:
            if connection is not None:
                try:
                    connection.close()
                except Exception:
                    pass
        return failure
