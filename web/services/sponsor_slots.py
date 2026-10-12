"""Explicitly configured first-party sponsor creatives; no third-party JS.

No slot is visible unless both destination and image are configured.
This module intentionally does not geo-target, infer age, or serve gambling ads.
Country-sensitive campaigns require a separate legal/provider review.
"""
import os
from urllib.parse import urlsplit


def _secure_url(raw):
    value = (raw or "").strip()
    if not value or len(value) > 2048 or any(ord(c) < 32 for c in value):
        return ""
    try:
        parts = urlsplit(value)
        if (
            parts.scheme.lower() != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
        ):
            return ""
    except ValueError:
        return ""
    return value


def get_sponsor_ads(placement):
    """Return at most two sidebar creatives or one match creative."""
    if placement not in ("home", "match"):
        raise ValueError("Unknown sponsor placement")
    result = []
    for number in range(1, 3 if placement == "home" else 2):
        key = f"MAGICSCORE_SPONSOR_{placement.upper()}_{number}"
        destination = _secure_url(os.environ.get(key + "_URL"))
        image = _secure_url(os.environ.get(key + "_IMAGE"))
        if not (destination and image):
            continue
        name = (os.environ.get(key + "_NAME") or "Sponsor").strip()[:100]
        requested_format = (os.environ.get(key + "_FORMAT") or "").lower()
        ad_format = (
            "tall" if placement == "home" and requested_format == "tall"
            else "wide" if placement == "match"
            else "compact"
        )
        result.append({
            "placement": placement,
            "destination": destination,
            "image": image,
            "name": name or "Sponsor",
            "format": ad_format,
        })
    return result
