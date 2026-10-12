"""YouTube provider foundation only. No runtime registration or live composition."""
from .client import (
    RecordingYouTubeTransport, YouTubeClient, YouTubeRequest, YouTubeTransport,
    YouTubePreparedUpload, YouTubeUploadSession, YouTubeVideo, create_live_youtube_client,
)
from .config import YouTubeConfig
from .tokens import OAuthToken, RecordingTokenProvider, TokenProvider
from .oauth import GoogleOAuthHTTPTransport, GoogleRefreshTokenProvider, create_live_youtube_token_provider

__all__ = [
    "RecordingYouTubeTransport", "YouTubeClient", "YouTubeRequest", "YouTubeTransport",
    "YouTubePreparedUpload", "YouTubeUploadSession", "YouTubeVideo", "create_live_youtube_client", "YouTubeConfig",
    "OAuthToken", "RecordingTokenProvider", "TokenProvider",
    "GoogleOAuthHTTPTransport", "GoogleRefreshTokenProvider", "create_live_youtube_token_provider",
]
