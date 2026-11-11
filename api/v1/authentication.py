from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed

from api.models import MobileAccessToken, oauth_token_digest


class MobileBearerAuthentication(BaseAuthentication):
    keyword = b"bearer"

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != self.keyword:
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid bearer token")
        try:
            raw = parts[1].decode("ascii")
        except UnicodeError as exc:
            raise AuthenticationFailed("Invalid bearer token") from exc
        token = MobileAccessToken.objects.select_related("user").filter(
            token_hash=oauth_token_digest(raw), revoked_at__isnull=True,
            expires_at__gt=timezone.now(),
        ).first()
        if token is None or not token.user.is_active:
            raise AuthenticationFailed("Expired or revoked bearer token")
        return token.user, token

    def authenticate_header(self, request):
        return "Bearer"
