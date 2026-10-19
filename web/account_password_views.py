"""Anonymous password recovery. No user existence enumeration on POST."""
from django.contrib.auth.views import PasswordResetView
from django.core.cache import cache
from django.http import HttpResponseRedirect
from django.utils.crypto import salted_hmac


class MagicscorePasswordResetView(PasswordResetView):
    """Best-effort per-email cooldown; edge rate limits still recommended."""

    def form_valid(self, form):
        email = form.cleaned_data["email"].strip().lower()
        key = "magicscore-password-reset:" + salted_hmac(
            "password-reset-throttle", email,
        ).hexdigest()
        # Identical UX for new/existing email and throttled requests.
        # Django's signed reset token expires after one hour and is single use.
        if not cache.add(key, "1", timeout=90):
            return HttpResponseRedirect(self.get_success_url())
        return super().form_valid(form)
