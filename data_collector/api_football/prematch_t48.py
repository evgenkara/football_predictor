"""Quota-safe API-Football prematch capture from T-48 to kickoff.

The three temporal slots are the successful-observation TTLs: T48 is valid
until T24, T24 until T6, and T6 until kickoff. Empty observations retry after
6h (predictions), 3h (injuries), or 2h (odds), at most three endpoint attempts
per fixture/kind/slot. Every completed provider response is append-only.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone as dt_timezone

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.api_football.prospective import (
    build_coverage_set,
    count_odds,
    parse_source_updated_at,
)
from data_collector.api_football.quota import QuotaPaused
from football.models import ExternalMatchId, ExternalProvider, ExternalSeasonId
from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
    ApiFootballPredictionSnapshot,
    ApiFootballPrematchCollectionState,
)


PROVIDER = ExternalProvider.API_FOOTBALL
ELIGIBLE_STATUSES = frozenset({"scheduled", "not_started", "upcoming"})
MAX_ATTEMPTS = 3
EMPTY_RETRY = {
    "predictions": timedelta(hours=6),
    "injuries": timedelta(hours=3),
    "odds": timedelta(hours=2),
}
ERROR_RETRY = timedelta(hours=1)
CONFIG = {
    "predictions": ("predictions", "predictions", ApiFootballPredictionSnapshot),
    "injuries": ("injuries", "injuries", ApiFootballInjurySnapshot),
    "odds": ("odds", "odds", ApiFootballOddsSnapshot),
}


class ProviderProvenanceConflict(ValueError):
    """Provider payload disagrees with the requested canonical fixture."""


def temporal_slot(hours_to_kickoff: float) -> str | None:
    if not 0 < hours_to_kickoff <= 48:
        return None
    if hours_to_kickoff > 24:
        return "T48"
    if hours_to_kickoff > 6:
        return "T24"
    return "T6"


def _number(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("%", "").strip())
    except (TypeError, ValueError):
        return None


class PrematchT48Collector:
    def __init__(self, *, kind, client, now=None, max_requests=100, clock=None):
        if kind not in CONFIG:
            raise ValueError(f"Unsupported prematch kind: {kind}")
        self.kind = kind
        self.client = client
        self.now = now or timezone.now()
        self.clock = clock or timezone.now
        self.max_requests = max_requests
        self.endpoint, self.coverage_key, self.model = CONFIG[kind]
        self.summary = {
            "kind": kind, "due": 0, "missing": 0, "fresh": 0, "empty": 0,
            "unavailable": 0, "failed": 0, "captured": 0,
            "useful": 0, "api_calls": 0, "quota_hold": None,
            "delivery_eligible": 0, "import_ack": "not_invoked",
            "identity_blocked": 0, "retry_deferred": 0,
            "retry_exhausted": 0, "coverage_error": None,
        }

    def run(self):
        try:
            links = list(
                ExternalMatchId.objects.filter(
                    provider=PROVIDER,
                    match__start_timestamp__gt=self.now,
                    match__start_timestamp__lte=self.now + timedelta(hours=48),
                    match__status__in=ELIGIBLE_STATUSES,
                )
                .select_related("match")
                .only(
                    "id", "provider", "external_id", "match_id",
                    "match__id", "match__season_id", "match__start_timestamp",
                    "match__status",
                )
                .order_by("match__start_timestamp", "match_id", "pk")
            )
            grouped = defaultdict(list)
            for link in links:
                grouped[link.match_id].append(link)

            candidates = []
            for rows in grouped.values():
                link = rows[0]
                hours = (link.match.start_timestamp - self.now).total_seconds() / 3600
                slot = temporal_slot(hours)
                if slot is None:
                    continue
                if len(rows) != 1:
                    self.summary["identity_blocked"] += 1
                    continue
                state, created = ApiFootballPrematchCollectionState.objects.get_or_create(
                    match_id=link.match_id,
                    kind=self.kind,
                    snapshot_label=slot,
                    selected_kickoff=link.match.start_timestamp,
                    defaults={
                        "fixture_id": str(link.external_id),
                        "first_seen_at": self.now,
                    },
                )
                if created:
                    self.summary["missing"] += 1
                if state.fixture_id != str(link.external_id):
                    state.status = state.Status.BLOCKED
                    state.last_error = "fixture_identity_changed"
                    state.save(update_fields=("status", "last_error"))
                    self.summary["identity_blocked"] += 1
                    continue
                if state.status == state.Status.CAPTURED:
                    self.summary["fresh"] += 1
                    continue
                if state.status == state.Status.UNAVAILABLE:
                    self.summary["unavailable"] += 1
                    continue
                if state.attempts >= MAX_ATTEMPTS:
                    self.summary["retry_exhausted"] += 1
                    continue
                if state.next_attempt_at and state.next_attempt_at > self.now:
                    if state.status == state.Status.EMPTY:
                        self.summary["empty"] += 1
                    self.summary["retry_deferred"] += 1
                    continue
                candidates.append((link, state, slot, hours))

            self.summary["due"] = len(candidates)
            if not candidates:
                return self._finish()

            try:
                coverage = build_coverage_set(
                    self._request("leagues", {}), self.coverage_key,
                )
            except QuotaPaused:
                raise
            except Exception as exc:
                self.summary["failed"] += 1
                self.summary["coverage_error"] = (
                    f"{type(exc).__name__}: {exc}"
                )[:255]
                return self._finish()
            season_ids = {link.match.season_id for link, _, _, _ in candidates}
            seasons = dict(
                ExternalSeasonId.objects.filter(
                    provider=PROVIDER, season_id__in=season_ids,
                ).values_list("season_id", "external_id")
            )

            for link, state, slot, hours in candidates:
                key = self._season_key(seasons.get(link.match.season_id))
                if key is None or key not in coverage:
                    state.status = state.Status.UNAVAILABLE
                    state.last_error = "provider_coverage_unavailable"
                    state.next_attempt_at = None
                    state.save(update_fields=("status", "last_error", "next_attempt_at"))
                    self.summary["unavailable"] += 1
                    continue
                if self.client.request_count >= self.max_requests:
                    self.summary["quota_hold"] = "cycle_budget"
                    break
                try:
                    raw = self._fetch_fixture(str(link.external_id))
                    self._validate_provider_rows(raw.get("response"), link)
                    captured_at = self.clock()
                    if captured_at >= link.match.start_timestamp:
                        raise ValueError("kickoff_reached_before_persist")
                    available = bool(raw.get("response") or [])
                    self._save_snapshot(
                        link=link, slot=slot, captured_at=captured_at,
                        raw=raw, available=available,
                    )
                    state.attempts += 1
                    state.last_attempt_at = captured_at
                    state.last_error = ""
                    if available:
                        state.status = state.Status.CAPTURED
                        state.consecutive_empty = 0
                        state.next_attempt_at = None
                        self.summary["useful"] += 1
                        self.summary["delivery_eligible"] += 1
                    else:
                        state.status = state.Status.EMPTY
                        state.consecutive_empty += 1
                        state.next_attempt_at = captured_at + EMPTY_RETRY[self.kind]
                        self.summary["empty"] += 1
                    state.save(update_fields=(
                        "attempts", "last_attempt_at", "last_error", "status",
                        "consecutive_empty", "next_attempt_at",
                    ))
                    self.summary["captured"] += 1
                except QuotaPaused:
                    raise
                except ProviderProvenanceConflict as exc:
                    state.attempts += 1
                    state.last_attempt_at = self.clock()
                    state.status = state.Status.BLOCKED
                    state.last_error = str(exc)[:255]
                    state.next_attempt_at = None
                    state.save(update_fields=(
                        "attempts", "last_attempt_at", "status", "last_error",
                        "next_attempt_at",
                    ))
                    self.summary["identity_blocked"] += 1
                except Exception as exc:
                    attempted = self.client.request_count > self.summary["api_calls"]
                    if attempted:
                        state.attempts += 1
                        state.last_attempt_at = self.clock()
                    state.status = state.Status.ERROR
                    state.last_error = f"{type(exc).__name__}: {exc}"[:255]
                    state.next_attempt_at = self.now + ERROR_RETRY
                    state.save(update_fields=(
                        "attempts", "last_attempt_at", "status", "last_error",
                        "next_attempt_at",
                    ))
                    self.summary["failed"] += 1
                finally:
                    self.summary["api_calls"] = self.client.request_count
        except QuotaPaused as exc:
            self.summary["quota_hold"] = exc.reason
        finally:
            self.client.close()
        return self._finish()

    def _request(self, endpoint, params):
        if self.client.request_count >= self.max_requests:
            self.summary["quota_hold"] = "cycle_budget"
            raise QuotaPaused("cycle_budget")
        return self.client.get(endpoint, params, use_cache=False)

    def _fetch_fixture(self, fixture_id):
        if self.kind != "odds":
            return self._request(self.endpoint, {"fixture": fixture_id})
        pages = []
        page = 1
        while True:
            payload = self._request("odds", {"fixture": fixture_id, "page": page})
            pages.append(payload)
            paging = payload.get("paging") or {}
            total = int(paging.get("total") or 1)
            current = int(paging.get("current") or page)
            if current >= total:
                break
            page = current + 1
        rows = []
        for payload in pages:
            rows.extend(payload.get("response") or [])
        return {"response": rows, "pages": pages, "paging": {"current": page, "total": page}}

    def _save_snapshot(self, *, link, slot, captured_at, raw, available):
        common = {
            "match_id": link.match_id,
            "fixture_id": str(link.external_id),
            "snapshot_label": slot,
            "kickoff": link.match.start_timestamp,
            "captured_at": captured_at,
            "hours_to_kickoff": (
                link.match.start_timestamp - captured_at
            ).total_seconds() / 3600,
            "available": available,
            "raw_data": raw,
        }
        with transaction.atomic():
            current = ExternalMatchId.objects.filter(
                match_id=link.match_id, provider=PROVIDER,
                external_id=link.external_id,
                match__start_timestamp=link.match.start_timestamp,
            )
            if current.count() != 1:
                raise ValueError("canonical_fixture_identity_changed")
            if self.kind == "predictions":
                row = (raw.get("response") or [{}])[0] or {}
                prediction = row.get("predictions") or {}
                percent = prediction.get("percent") or {}
                winner = prediction.get("winner") or {}
                goals = prediction.get("goals") or {}
                common.update(
                    home_probability=(lambda v: v / 100 if v is not None else None)(_number(percent.get("home"))),
                    draw_probability=(lambda v: v / 100 if v is not None else None)(_number(percent.get("draw"))),
                    away_probability=(lambda v: v / 100 if v is not None else None)(_number(percent.get("away"))),
                    winner_team_id=str(winner.get("id") or ""),
                    winner_name=winner.get("name") or "",
                    winner_comment=winner.get("comment") or "",
                    win_or_draw=prediction.get("win_or_draw"),
                    under_over=prediction.get("under_over") or "",
                    home_goals_line=str(goals.get("home") or ""),
                    away_goals_line=str(goals.get("away") or ""),
                    advice=prediction.get("advice") or "",
                )
            elif self.kind == "injuries":
                common["injury_count"] = len(raw.get("response") or [])
            else:
                rows = raw.get("response") or []
                bookmaker_count, bet_count = count_odds(rows)
                common.update(
                    source_updated_at=parse_source_updated_at(rows),
                    bookmaker_count=bookmaker_count,
                    bet_count=bet_count,
                )
            self.model.objects.create(**common)

    def _validate_provider_rows(self, rows, link):
        if not isinstance(rows, list):
            raise ValueError("Malformed API response list")
        expected_id = str(link.external_id)
        expected_kickoff = link.match.start_timestamp.astimezone(dt_timezone.utc)
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Malformed API response row")
            if "fixture" not in row:
                continue
            fixture = row["fixture"]
            if not isinstance(fixture, dict):
                raise ProviderProvenanceConflict("provider fixture is not an object")
            observed_id = fixture.get("id")
            if observed_id is not None and str(observed_id) != expected_id:
                raise ProviderProvenanceConflict(
                    f"fixture_id_mismatch expected={expected_id} observed={observed_id}"
                )
            observed_times = []
            if fixture.get("date") is not None:
                parsed = parse_datetime(str(fixture["date"]))
                if parsed is None:
                    raise ProviderProvenanceConflict("fixture_date_unparseable")
                if timezone.is_naive(parsed):
                    parsed = timezone.make_aware(parsed, dt_timezone.utc)
                observed_times.append(parsed.astimezone(dt_timezone.utc))
            if fixture.get("timestamp") is not None:
                try:
                    observed_times.append(datetime.fromtimestamp(
                        int(fixture["timestamp"]), tz=dt_timezone.utc,
                    ))
                except (TypeError, ValueError, OverflowError) as exc:
                    raise ProviderProvenanceConflict(
                        "fixture_timestamp_unparseable"
                    ) from exc
            for observed in observed_times:
                if observed != expected_kickoff:
                    raise ProviderProvenanceConflict(
                        "fixture_kickoff_mismatch "
                        f"expected={expected_kickoff.isoformat()} "
                        f"observed={observed.isoformat()}"
                    )

    @staticmethod
    def _season_key(value):
        if not value or ":" not in value:
            return None
        league, season = value.split(":", 1)
        return (league, season) if league and season else None

    def _finish(self):
        self.summary["api_calls"] = self.client.request_count
        return dict(self.summary)
