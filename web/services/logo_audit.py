from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone as datetime_timezone
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image, UnidentifiedImageError

from web.services.logo_registry import (
    PROJECT_ROOT,
    TEAM_LOGO_REGISTRY,
    verified_logo_asset,
)
from web.services.media import (
    UNAVAILABLE_TEAM_LOGOS,
    provider_team_logo_url,
    resolve_team_logo,
)


VERIFIED_VALID = "VERIFIED_VALID"
KNOWN_PLACEHOLDER = "KNOWN_PLACEHOLDER"
HTTP_MISSING = "HTTP_MISSING"
HTTP_FORBIDDEN = "HTTP_FORBIDDEN"
RATE_LIMITED = "RATE_LIMITED"
NETWORK_ERROR = "NETWORK_ERROR"
INVALID_IMAGE = "INVALID_IMAGE"
WRONG_IDENTITY = "WRONG_IDENTITY"
NO_SOURCE = "NO_SOURCE"
UNVERIFIED = "UNVERIFIED"
LICENSE_UNCLEAR = "LICENSE_UNCLEAR"

AUDIT_STATUSES = {
    VERIFIED_VALID,
    KNOWN_PLACEHOLDER,
    HTTP_MISSING,
    HTTP_FORBIDDEN,
    RATE_LIMITED,
    NETWORK_ERROR,
    INVALID_IMAGE,
    WRONG_IDENTITY,
    NO_SOURCE,
    UNVERIFIED,
    LICENSE_UNCLEAR,
}

KNOWN_PLACEHOLDER_SHA256 = {
    # API-Football's 150x150 grey "image not available" response. The same
    # bytes are returned with HTTP 200 for multiple team IDs.
    "72f0bbb253ab54961cd5d66148e55aceb3e6bc9823da43e57a6e0812e5427430",
    # API-Football's transparent generic shield. Verified independently on
    # five unrelated team IDs during the Stage 2C prospective-fixture audit.
    "b602abdd01273f6dd29855a6aed585747243148768da4a5a54e3cebd9989fd36",
}
MAX_IMAGE_BYTES = 5 * 1024 * 1024
FRESH_NETWORK_DAYS = 7
NETWORK_FIELDS = (
    "http_status",
    "content_type",
    "content_length",
    "image_width",
    "image_height",
    "sha256",
    "known_placeholder",
    "asset_available",
    "audit_status",
    "checked_at",
    "error",
)


@dataclass
class LogoAuditRecord:
    team_id: int
    team_name: str
    provider: str | None
    provider_team_id: str | None
    candidate_logo_url: str | None
    resolution_source: str
    http_status: int | None
    content_type: str | None
    content_length: int | None
    image_width: int | None
    image_height: int | None
    sha256: str | None
    known_placeholder: bool
    asset_available: bool
    identity_verified: bool
    usage_permission: str
    audit_status: str
    checked_at: str
    error: str | None = None

    def to_dict(self):
        return asdict(self)


class NetworkLimitReached(Exception):
    pass


class NetworkProbe:
    def __init__(
        self,
        fetcher,
        *,
        request_interval=1.0,
        max_requests=100,
        initial_cache=None,
        sleeper=time.sleep,
        clock=time.monotonic,
    ):
        self.fetcher = fetcher
        self.request_interval = request_interval
        self.max_requests = max_requests
        self.cache = dict(initial_cache or {})
        self.sleeper = sleeper
        self.clock = clock
        self.request_count = 0
        self.last_request_at = None

    def inspect(self, record):
        cached = self.cache.get(record.candidate_logo_url)
        if cached:
            return copy_network_observation(record, cached)

        if self.request_count >= self.max_requests:
            raise NetworkLimitReached

        if self.last_request_at is not None:
            elapsed = self.clock() - self.last_request_at
            if elapsed < self.request_interval:
                self.sleeper(self.request_interval - elapsed)

        record = self.fetcher(record)
        self.last_request_at = self.clock()
        self.request_count += 1

        if record.http_status == 200:
            self.cache[record.candidate_logo_url] = record.to_dict()

        return record


def utc_now_iso():
    return datetime.now(datetime_timezone.utc).isoformat().replace(
        "+00:00",
        "Z",
    )


def _api_raw_logo(team):
    return (
        (team.raw_data or {})
        .get("api_football", {})
        .get("logo")
    )


def _external_identity(team):
    identities = list(getattr(team, "_audit_external_ids", ()))
    api_identity = next(
        (
            identity
            for identity in identities
            if identity.provider == "api_football"
        ),
        None,
    )
    return api_identity or (identities[0] if identities else None)


def build_team_record(team, *, checked_at=None):
    checked_at = checked_at or utc_now_iso()
    identity = _external_identity(team)

    if identity is None:
        return LogoAuditRecord(
            team_id=team.pk,
            team_name=team.name,
            provider=None,
            provider_team_id=None,
            candidate_logo_url=None,
            resolution_source="no_provider_identity",
            http_status=None,
            content_type=None,
            content_length=None,
            image_width=None,
            image_height=None,
            sha256=None,
            known_placeholder=False,
            asset_available=False,
            identity_verified=False,
            usage_permission="unknown",
            audit_status=NO_SOURCE,
            checked_at=checked_at,
        )

    provider_id = str(identity.external_id or "").strip()
    registry_entry = TEAM_LOGO_REGISTRY.get(team.pk)
    registry_identity_matches = bool(
        registry_entry
        and registry_entry.identity_provider == identity.provider
        and registry_entry.provider_id == provider_id
    )
    identity_verified = bool(
        registry_identity_matches
        and registry_entry.identity_verified
    )
    usage_permission = (
        registry_entry.usage_permission
        if registry_identity_matches
        else "unclear"
    )

    if identity.provider != "api_football":
        return LogoAuditRecord(
            team_id=team.pk,
            team_name=team.name,
            provider=identity.provider,
            provider_team_id=provider_id or None,
            candidate_logo_url=None,
            resolution_source="unsupported_provider_identity",
            http_status=None,
            content_type=None,
            content_length=None,
            image_width=None,
            image_height=None,
            sha256=None,
            known_placeholder=False,
            asset_available=False,
            identity_verified=identity_verified,
            usage_permission=usage_permission,
            audit_status=NO_SOURCE,
            checked_at=checked_at,
        )

    candidate_url = provider_team_logo_url(provider_id)

    if candidate_url is None:
        return LogoAuditRecord(
            team_id=team.pk,
            team_name=team.name,
            provider=identity.provider,
            provider_team_id=provider_id or None,
            candidate_logo_url=None,
            resolution_source="invalid_provider_identity",
            http_status=None,
            content_type=None,
            content_length=None,
            image_width=None,
            image_height=None,
            sha256=None,
            known_placeholder=False,
            asset_available=False,
            identity_verified=False,
            usage_permission=usage_permission,
            audit_status=WRONG_IDENTITY,
            checked_at=checked_at,
        )

    if registry_entry and not registry_identity_matches:
        initial_status = WRONG_IDENTITY
        source = "registry_identity_mismatch"
    elif provider_id in UNAVAILABLE_TEAM_LOGOS:
        initial_status = KNOWN_PLACEHOLDER
        source = "known_placeholder_catalog"
    else:
        initial_status = (
            LICENSE_UNCLEAR
            if identity_verified and usage_permission != "permitted"
            else UNVERIFIED
        )
        raw_logo = _api_raw_logo(team)
        source = (
            "api_football_raw"
            if raw_logo == candidate_url
            else "api_football_constructed"
        )

    resolved = resolve_team_logo(
        provider_id,
        team_id=team.pk,
        raw_logo_url=_api_raw_logo(team),
    )
    hosted_asset = verified_logo_asset(
        team_id=team.pk,
        provider_id=provider_id,
    )

    if hosted_asset and resolved.status == "verified_hosted":
        local_path = (
            PROJECT_ROOT / hosted_asset.local_asset_path
            if hosted_asset.local_asset_path
            else None
        )
        dimensions = None
        if local_path and local_path.is_file():
            try:
                with Image.open(local_path) as image:
                    dimensions = (image.width, image.height)
            except (UnidentifiedImageError, OSError, ValueError):
                dimensions = None

        return LogoAuditRecord(
            team_id=team.pk,
            team_name=team.name,
            provider=identity.provider,
            provider_team_id=provider_id,
            candidate_logo_url=resolved.url,
            resolution_source="verified_hosted",
            http_status=None,
            content_type=f"image/{hosted_asset.format.lower()}",
            content_length=(
                local_path.stat().st_size
                if local_path and local_path.is_file()
                else None
            ),
            image_width=dimensions[0] if dimensions else None,
            image_height=dimensions[1] if dimensions else None,
            sha256=hosted_asset.sha256,
            known_placeholder=False,
            asset_available=True,
            identity_verified=True,
            usage_permission=hosted_asset.usage_permission,
            audit_status=VERIFIED_VALID,
            checked_at=checked_at,
        )

    return LogoAuditRecord(
        team_id=team.pk,
        team_name=team.name,
        provider=identity.provider,
        provider_team_id=provider_id,
        candidate_logo_url=candidate_url,
        resolution_source=source,
        http_status=None,
        content_type=None,
        content_length=None,
        image_width=None,
        image_height=None,
        sha256=None,
        known_placeholder=(initial_status == KNOWN_PLACEHOLDER),
        asset_available=False,
        identity_verified=identity_verified,
        usage_permission=usage_permission,
        audit_status=initial_status,
        checked_at=checked_at,
    )


def _image_dimensions(content):
    try:
        with Image.open(BytesIO(content)) as image:
            image.verify()
        with Image.open(BytesIO(content)) as image:
            return image.width, image.height
    except (UnidentifiedImageError, OSError, ValueError):
        return None


def apply_http_result(record, *, status_code, headers, content):
    record.http_status = int(status_code)
    record.content_type = str(headers.get("content-type") or "").split(
        ";",
        1,
    )[0].strip().lower() or None
    record.content_length = len(content)
    record.checked_at = utc_now_iso()
    record.error = None

    if status_code == 404:
        record.audit_status = HTTP_MISSING
        record.asset_available = False
        return record

    if status_code == 403:
        record.audit_status = HTTP_FORBIDDEN
        record.asset_available = False
        return record

    if status_code == 429:
        record.audit_status = RATE_LIMITED
        record.asset_available = False
        return record

    if status_code != 200:
        record.audit_status = NETWORK_ERROR
        record.asset_available = False
        record.error = f"HTTP {status_code}"
        return record

    if len(content) > MAX_IMAGE_BYTES:
        record.audit_status = INVALID_IMAGE
        record.asset_available = False
        record.error = "image exceeds audit byte limit"
        return record

    if not (record.content_type or "").startswith("image/"):
        record.audit_status = INVALID_IMAGE
        record.asset_available = False
        record.error = "response MIME is not an image"
        return record

    dimensions = _image_dimensions(content)
    if dimensions is None:
        record.audit_status = INVALID_IMAGE
        record.asset_available = False
        record.error = "response bytes are not a supported image"
        return record

    record.image_width, record.image_height = dimensions
    record.sha256 = hashlib.sha256(content).hexdigest()
    record.known_placeholder = (
        record.sha256 in KNOWN_PLACEHOLDER_SHA256
    )

    if record.known_placeholder:
        record.audit_status = KNOWN_PLACEHOLDER
        record.asset_available = False
    elif not record.identity_verified:
        record.audit_status = UNVERIFIED
        record.asset_available = True
    elif record.usage_permission != "permitted":
        record.audit_status = LICENSE_UNCLEAR
        record.asset_available = True
    else:
        record.audit_status = VERIFIED_VALID
        record.asset_available = True

    return record


def apply_network_error(record, error):
    record.http_status = None
    record.audit_status = NETWORK_ERROR
    record.asset_available = False
    record.checked_at = utc_now_iso()
    record.error = type(error).__name__
    return record


def fetch_logo(client, record):
    try:
        with client.stream("GET", record.candidate_logo_url) as response:
            chunks = []
            size = 0
            for chunk in response.iter_bytes():
                chunks.append(chunk)
                size += len(chunk)
                if size > MAX_IMAGE_BYTES:
                    break
            content = b"".join(chunks)
    except httpx.HTTPError as error:
        return apply_network_error(record, error)

    return apply_http_result(
        record,
        status_code=response.status_code,
        headers=response.headers,
        content=content,
    )


def copy_network_observation(record, observation):
    for field in NETWORK_FIELDS:
        setattr(record, field, observation.get(field))
    return record


def load_jsonl_checkpoint(path, *, now=None):
    path = Path(path)
    now = now or datetime.now(datetime_timezone.utc)
    by_team = {}
    fresh_by_url = {}

    if not path.exists():
        return by_team, fresh_by_url

    with path.open(encoding="utf-8") as source:
        for line in source:
            try:
                record = json.loads(line)
            except (json.JSONDecodeError, TypeError):
                continue

            team_id = record.get("team_id")
            if isinstance(team_id, int):
                by_team[team_id] = record

            url = record.get("candidate_logo_url")
            checked_at = record.get("checked_at")
            if not url or record.get("http_status") != 200 or not checked_at:
                continue

            try:
                checked = datetime.fromisoformat(
                    checked_at.replace("Z", "+00:00")
                )
            except (TypeError, ValueError):
                continue

            if now - checked <= timedelta(days=FRESH_NETWORK_DAYS):
                fresh_by_url[url] = record

    return by_team, fresh_by_url


def summarize(records):
    summary = {status: 0 for status in sorted(AUDIT_STATUSES)}
    summary["TOTAL"] = 0
    summary["INITIALS_FALLBACK"] = 0
    available_hash_counts = {}

    for record in records:
        status = record["audit_status"]
        summary[status] = summary.get(status, 0) + 1
        summary["TOTAL"] += 1
        if status in {
            KNOWN_PLACEHOLDER,
            HTTP_MISSING,
            HTTP_FORBIDDEN,
            INVALID_IMAGE,
            WRONG_IDENTITY,
            NO_SOURCE,
        }:
            summary["INITIALS_FALLBACK"] += 1
        image_hash = record.get("sha256")
        if record.get("asset_available") and image_hash:
            available_hash_counts[image_hash] = (
                available_hash_counts.get(image_hash, 0) + 1
            )

    verified = summary.get(VERIFIED_VALID, 0)
    summary["VERIFIED_COVERAGE"] = (
        verified / summary["TOTAL"]
        if summary["TOTAL"]
        else 0.0
    )
    repeated_counts = [
        count for count in available_hash_counts.values() if count > 1
    ]
    summary["REPEATED_IMAGE_HASHES"] = len(repeated_counts)
    summary["REPEATED_IMAGE_RECORDS"] = sum(repeated_counts)
    return summary
