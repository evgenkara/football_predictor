"""ORM-independent VIDEO contracts; exact immutable bytes and single attempts."""
import hashlib
import json
import re
import time
from dataclasses import dataclass, field, replace
from threading import Lock
from typing import Protocol
from urllib.parse import parse_qsl, urlsplit
from weakref import WeakKeyDictionary

from content_engine.publication_metadata import valid_youtube_title

from .config import YouTubeConfig
from .errors import Phase, YouTubeFailure, map_failure
from .tokens import OAuthToken, TokenProvider


@dataclass(frozen=True)
class YouTubeRequest:
    title: str = field(repr=False)
    description: str = field(repr=False)
    privacy_status: str
    video_bytes: bytes = field(repr=False)
    mime_type: str = "video/mp4"

    def __post_init__(self):
        valid = valid_youtube_title(self.title)
        try:
            valid = (valid and isinstance(self.description, str)
                     and len(self.title.encode("utf-8")) <= 400
                     and len(self.description.encode("utf-8")) <= 5000
                     and not any(c in self.description for c in "<>")
                     and not any(ord(c) < 32 and c not in "\n\r\t"
                                 for c in self.title + self.description))
        except UnicodeError:
            valid = False
        if (not valid or self.privacy_status not in ("private", "unlisted", "public")
                or self.mime_type != "video/mp4"
                or type(self.video_bytes) is not bytes or not self.video_bytes):
            raise map_failure(YouTubeFailure(Phase.SESSION))

    def metadata_bytes(self):
        return json.dumps({"snippet": {"title": self.title, "description": self.description},
                           "status": {"privacyStatus": self.privacy_status}},
                          ensure_ascii=True, separators=(",", ":")).encode("utf-8")

    def fingerprint(self):
        return hashlib.sha256(self.metadata_bytes() + b"\0" + self.video_bytes).hexdigest()


def validate_session_url(value):
    """Accept only the pinned Google upload route and opaque upload_id query.

    No userinfo, arbitrary subdomains, ports, fragments, escapes in path, or
    redirects. Protocol variants require review before expanding this allowlist.
    """
    valid = False
    if isinstance(value, str) and len(value) <= 8192 and all(33 <= ord(c) <= 126 for c in value):
        try:
            url = urlsplit(value)
            pairs = parse_qsl(url.query, keep_blank_values=True, strict_parsing=True)
            params = dict(pairs)
            valid = (url.scheme == "https" and url.netloc == "www.googleapis.com"
                     and url.path == "/upload/youtube/v3/videos" and not url.fragment
                     and len(params) == len(pairs) and bool(params.get("upload_id"))
                     and set(params) <= {"upload_id", "uploadType", "part"}
                     and params.get("uploadType", "resumable") == "resumable"
                     and params.get("part", "snippet,status") == "snippet,status"
                     and re.fullmatch(r"[A-Za-z0-9_-]{1,4096}", params["upload_id"]) is not None)
        except ValueError:
            pass
    if not valid:
        raise map_failure(YouTubeFailure(Phase.SESSION))
    return value


@dataclass(frozen=True, repr=False)
class YouTubeUploadSession:
    url: str
    fingerprint: str
    owner: object = field(compare=False)

    def __post_init__(self):
        validate_session_url(self.url)

    def __repr__(self):
        return "YouTubeUploadSession(<redacted>)"


@dataclass(frozen=True)
class YouTubeVideo:
    video_id: str

    def __post_init__(self):
        if not isinstance(self.video_id, str) or re.fullmatch(r"[A-Za-z0-9_-]{11}", self.video_id) is None:
            raise map_failure(YouTubeFailure(Phase.UPLOAD, ambiguous=True))


class YouTubeTransport(Protocol):
    def start_session(self, request: YouTubeRequest, token: OAuthToken) -> YouTubeUploadSession | YouTubeFailure:
        ...

    def upload(self, session: YouTubeUploadSession, request: YouTubeRequest,
               token: OAuthToken) -> YouTubeVideo | YouTubeFailure:
        ...


class YouTubePreparedUpload:
    """Opaque process-local capability; all upload data stays in its owner client."""
    __slots__ = ("__weakref__",)

    def __repr__(self):
        return "YouTubePreparedUpload(<redacted>)"


class YouTubeClient:
    def __init__(self, *, transport: YouTubeTransport, token_provider: TokenProvider, clock=time.time):
        self._transport = transport
        self._tokens = token_provider
        self._clock = clock
        self._prepared = WeakKeyDictionary()
        self._prepared_lock = Lock()

    def upload_video(self, request: YouTubeRequest) -> YouTubeVideo:
        return self.finish_upload(self.start_upload(request))

    def start_upload(self, request: YouTubeRequest) -> YouTubePreparedUpload:
        """Acquire token and create a session. Never submit MP4 bytes here."""
        if not isinstance(request, YouTubeRequest):
            raise map_failure(YouTubeFailure(Phase.SESSION))
        # Snapshot into the exact base type: caller retains no reference to it.
        request = YouTubeRequest(request.title, request.description, request.privacy_status,
                                 request.video_bytes, request.mime_type)
        # Catch outside the eventual raise: raw exceptions must not survive as context.
        try:
            token = self._tokens.get_token()
        except OSError:
            token = YouTubeFailure(Phase.TOKEN, network=True)
        except Exception:
            token = YouTubeFailure(Phase.TOKEN, configuration=True)
        if isinstance(token, YouTubeFailure):
            raise map_failure(replace(token, phase=Phase.TOKEN, ambiguous=False))
        if not isinstance(token, OAuthToken):
            raise map_failure(YouTubeFailure(Phase.TOKEN, configuration=True))
        token.validate(self._clock())
        try:
            session = self._transport.start_session(request, token)
        except OSError:
            session = YouTubeFailure(Phase.SESSION, network=True)
        except Exception:
            session = YouTubeFailure(Phase.SESSION)
        if isinstance(session, YouTubeFailure):
            raise map_failure(replace(session, phase=Phase.SESSION, ambiguous=False))
        if not isinstance(session, YouTubeUploadSession):
            raise map_failure(YouTubeFailure(Phase.SESSION))
        if session.fingerprint != request.fingerprint():
            raise map_failure(YouTubeFailure(Phase.SESSION))
        prepared = YouTubePreparedUpload()
        with self._prepared_lock:
            self._prepared[prepared] = (self, session, request, token)
        return prepared

    def finish_upload(self, prepared: YouTubePreparedUpload) -> YouTubeVideo:
        """Consume one owner-bound handle before attempting the exact byte PUT.

        The caller may abandon the handle at the deadline without submitting media.
        No request override, retry, session persistence or refresh occurs here.
        """
        if type(prepared) is not YouTubePreparedUpload:
            raise map_failure(YouTubeFailure(Phase.SESSION))
        with self._prepared_lock:
            entry = self._prepared.get(prepared)
            if entry is None or entry[0] is not self:
                raise map_failure(YouTubeFailure(Phase.SESSION))
            del self._prepared[prepared]
        _, session, request, token = entry
        try:
            result = self._transport.upload(session, request, token)
        except Exception:
            result = YouTubeFailure(Phase.UPLOAD, ambiguous=True)
        if isinstance(result, YouTubeFailure):
            raise map_failure(replace(result, phase=Phase.UPLOAD))
        if not isinstance(result, YouTubeVideo):
            raise map_failure(YouTubeFailure(Phase.UPLOAD, ambiguous=True))
        return result


def create_live_youtube_client(*, token_provider: TokenProvider, timeout_seconds: float,
                               config: YouTubeConfig | None = None):
    """Explicit validation/composition only; performs no IO or token acquisition.

    The injected refresh-capable provider owns OAuth lifecycle and is configured
    by the future composition root. Config credentials never enter upload HTTP.
    """
    from .http import YouTubeHTTPTransport
    (config if config is not None else YouTubeConfig.from_environment()).validate()
    return YouTubeClient(transport=YouTubeHTTPTransport(timeout_seconds=timeout_seconds),
                         token_provider=token_provider)


class RecordingYouTubeTransport:
    def __init__(self):
        self._sessions = {}
        self.invocations = []

    def start_session(self, request, token):
        fingerprint = request.fingerprint()
        session = YouTubeUploadSession(
            "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=" + fingerprint,
            fingerprint, self)
        self._sessions[id(session)] = session
        self.invocations.append((Phase.SESSION, fingerprint))
        return session

    def upload(self, session, request, token):
        if self._sessions.pop(id(session), None) is not session or session.fingerprint != request.fingerprint():
            return YouTubeFailure(Phase.UPLOAD)
        self.invocations.append((Phase.UPLOAD, request.fingerprint()))
        return YouTubeVideo(request.fingerprint()[:11])
