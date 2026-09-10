from datetime import (
    timedelta,
    timezone as datetime_timezone,
)

from data_collector.api_football.quota import QuotaPaused
from data_collector.services.odds_diagnostics import backlog_metrics

from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from data_collector.api_football.client import (
    ApiFootballClient,
)
from football.models import (
    ExternalMatchId,
    ExternalProvider,
    ExternalSeasonId,
)
from predictions.models import (
    ApiFootballInjurySnapshot,
    ApiFootballOddsSnapshot,
)


PROVIDER = ExternalProvider.API_FOOTBALL
SNAPSHOT_LABEL = "T24"


class ProspectiveCollectionPaused(Exception):
    """Internal signal for a normal quota stop."""


class FixtureNoLongerProspective(Exception):
    """The fixture reached kickoff while its snapshot was fetched."""


def build_coverage_set(data, coverage_key):
    if not isinstance(data, dict):
        raise ValueError("Malformed /leagues response")

    rows = data.get("response")
    if not isinstance(rows, list):
        raise ValueError("Malformed /leagues response list")

    enabled = set()

    for item in rows:
        if not isinstance(item, dict):
            continue

        league = item.get("league") or {}
        league_id = league.get("id")
        seasons = item.get("seasons") or []

        if league_id is None or not isinstance(seasons, list):
            continue

        for season in seasons:
            if not isinstance(season, dict):
                continue

            year = season.get("year")
            coverage = season.get("coverage") or {}

            if (
                year is not None
                and isinstance(coverage, dict)
                and coverage.get(coverage_key, False)
            ):
                enabled.add((str(league_id), str(year)))

    return enabled


def parse_source_updated_at(rows):
    """Return the latest safely parseable API odds update timestamp."""
    timestamps = []

    for row in rows:
        if not isinstance(row, dict):
            continue

        value = row.get("update")
        if not isinstance(value, str):
            continue

        parsed = parse_datetime(value)
        if parsed is None:
            continue

        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(
                parsed,
                datetime_timezone.utc,
            )

        timestamps.append(parsed)

    return max(timestamps) if timestamps else None


def count_odds(rows):
    """
    Return (unique bookmakers, bookmaker/bet blocks).

    A bet block is one item in a bookmaker's ``bets`` list. This is
    deliberately not a count of selections in each bet's ``values``.
    """
    bookmakers = set()
    bet_blocks = 0

    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Malformed odds response row")

        row_bookmakers = row.get("bookmakers") or []
        if not isinstance(row_bookmakers, list):
            raise ValueError("Malformed odds bookmakers list")

        for bookmaker in row_bookmakers:
            if not isinstance(bookmaker, dict):
                raise ValueError("Malformed odds bookmaker")

            bookmaker_id = bookmaker.get("id")
            bookmaker_name = bookmaker.get("name")
            identity = (
                ("id", str(bookmaker_id))
                if bookmaker_id is not None
                else ("name", str(bookmaker_name or ""))
            )
            bookmakers.add(identity)

            bets = bookmaker.get("bets") or []
            if not isinstance(bets, list):
                raise ValueError("Malformed odds bets list")
            bet_blocks += len(bets)

    return len(bookmakers), bet_blocks


def save_odds_observation(link, observation):
    """Persist a complete observation; the first committed success wins.

    Call only after fetching all pages, without an enclosing network transaction.
    Repeated empty observations leave the original placeholder untouched.
    """
    with transaction.atomic():
        snapshot, created = (
            ApiFootballOddsSnapshot.objects.select_for_update().get_or_create(
                match_id=link.match_id,
                snapshot_label=SNAPSHOT_LABEL,
                defaults=observation,
            )
        )
        if not created and snapshot.available:
            return snapshot, "terminal"

        # Re-read canonical provenance after the request as it may have changed.
        current = ExternalMatchId.objects.select_related("match").get(pk=link.pk)
        if (
            current.provider != PROVIDER
            or current.match_id != link.match_id
            or str(current.external_id) != observation["fixture_id"]
            or snapshot.fixture_id != observation["fixture_id"]
            or snapshot.kickoff != observation["kickoff"]
            or current.match.start_timestamp != observation["kickoff"]
        ):
            raise ValueError(
                f"Odds snapshot provenance mismatch: match={link.match_id} "
                f"stored_fixture={snapshot.fixture_id} current_fixture={current.external_id} "
                f"observed_fixture={observation['fixture_id']} stored_kickoff={snapshot.kickoff.isoformat()} "
                f"canonical_kickoff={current.match.start_timestamp.isoformat()} "
                f"observed_kickoff={observation['kickoff'].isoformat()}"
            )
        if observation["captured_at"] >= observation["kickoff"]:
            raise FixtureNoLongerProspective("Odds capture must precede kickoff")

        if created:
            return snapshot, "created"
        if not observation["available"]:
            return snapshot, "still_empty"

        fields = (
            "available", "captured_at", "hours_to_kickoff", "raw_data",
            "source_updated_at", "bookmaker_count", "bet_count",
        )
        observation = dict(observation)
        observation["hours_to_kickoff"] = (
            observation["kickoff"] - observation["captured_at"]
        ).total_seconds() / 3600.0
        for field in fields:
            setattr(snapshot, field, observation[field])
        snapshot.save(update_fields=fields)
        return snapshot, "promoted"


class ProspectiveContextCollector:
    """Shared, narrowly scoped T24 collector for injuries and odds."""

    CONFIG = {
        "injuries": {
            "endpoint": "injuries",
            "coverage_key": "injuries",
            "model": ApiFootballInjurySnapshot,
        },
        "odds": {
            "endpoint": "odds",
            "coverage_key": "odds",
            "model": ApiFootballOddsSnapshot,
        },
    }

    def __init__(
        self,
        kind,
        hours_min=6.0,
        hours_max=30.0,
        max_requests=1200,
        request_interval=0.25,
        daily_reserve=100,
        logger=None,
        error_logger=None,
        client=None,
        now=None,
    ):
        if kind not in self.CONFIG:
            raise ValueError(f"Unknown prospective kind: {kind}")

        self.kind = kind
        self.config = self.CONFIG[kind]
        self.hours_min = hours_min
        self.hours_max = hours_max
        self.max_requests = max_requests
        self.daily_reserve = daily_reserve
        self.logger = logger or print
        self.error_logger = error_logger or self.logger
        self.now = now or timezone.now()
        self.client = client or ApiFootballClient(
            min_request_interval=request_interval,
        )

        # ApiFootballClient applies this reserve before every attempt.
        self.client.daily_reserve = daily_reserve
        self.stop_reason = None
        self._active_kickoff = None

        self.candidates = 0
        self.created = 0
        self.available = 0
        self.empty = 0
        self.existing_skipped = 0
        self.coverage_skipped = 0
        self.failed = 0
        self.bookmakers_captured = 0
        self.bet_blocks_captured = 0
        self.retry_candidates = 0
        self.retry_attempted = 0
        self.retry_promoted = 0
        self.retry_still_empty = 0
        self.successful_existing_skipped = 0
        self.candidate_evidence = {}

    def run(self):
        try:
            links = list(self._candidate_links())
            self.candidates = len(links)

            existing = dict(
                self.config["model"].objects.filter(
                    match_id__in=[link.match_id for link in links],
                    snapshot_label=SNAPSHOT_LABEL,
                ).values_list("match_id", "available")
            )
            retry_ids = set()
            if self.kind == "odds":
                retry_ids = {
                    pk for pk, available in existing.items() if not available
                }
                existing_match_ids = set(existing) - retry_ids
                self.retry_candidates = len(retry_ids)
                self.successful_existing_skipped = len(existing_match_ids)
            else:
                existing_match_ids = set(existing)
            self.existing_skipped = sum(
                link.match_id in existing_match_ids
                for link in links
            )
            pending = [
                link
                for link in links
                if link.match_id not in existing_match_ids
            ]
            if self.kind == "odds":
                # Earliest deadline first; at identical kickoff give an unobserved
                # fixture its first chance before spending another empty retry.
                pending.sort(key=lambda link: (link.match.start_timestamp,
                             link.match_id in retry_ids, str(link.external_id), link.pk))
                self.candidate_evidence = {
                    link.match_id: {
                        "match_id": link.match_id, "fixture_id": str(link.external_id),
                        "season_id": link.match.season_id,
                        "kickoff": link.match.start_timestamp.isoformat(),
                        "selected_at": self.now.isoformat(),
                        "hours_to_kickoff": (link.match.start_timestamp-self.now).total_seconds()/3600,
                        "initial_state": "available" if existing.get(link.match_id) else
                                         "unavailable" if link.match_id in existing else "absent",
                        "outcome": "terminal" if link.match_id in existing_match_ids else "not_attempted",
                        "requests": 0, "coverage": None,
                    } for link in links
                }

            if self.kind == "odds":
                for rank, link in enumerate(pending, 1):
                    self.candidate_evidence[link.match_id]["priority_rank"] = rank

            if not pending:
                self.stop_reason = "completed"
                return self.summary()

            coverage_data = self._request(
                "leagues",
                {},
            )
            coverage = build_coverage_set(
                coverage_data,
                self.config["coverage_key"],
            )

            season_ids = {link.match.season_id for link in pending}
            season_links = {
                row.season_id: row.external_id
                for row in ExternalSeasonId.objects.filter(
                    provider=PROVIDER,
                    season_id__in=season_ids,
                )
            }

            if self.kind == "odds":
                for link in pending:
                    key = self._season_key(season_links.get(link.match.season_id))
                    item = self.candidate_evidence[link.match_id]
                    item["coverage"] = key in coverage if key else False
                    if not item["coverage"]:
                        item["outcome"] = "coverage_skipped"

                self.coverage_skipped = sum(e["coverage"] is False for e in self.candidate_evidence.values())

            for link in pending:
                evidence = self.candidate_evidence.get(link.match_id)
                season_key = self._season_key(
                    season_links.get(link.match.season_id)
                )
                if season_key is None or season_key not in coverage:
                    if evidence is not None:
                        evidence.update(coverage=False, outcome="coverage_skipped")
                    if self.kind != "odds":
                        self.coverage_skipped += 1
                    continue
                if evidence is not None:
                    evidence["coverage"] = True

                requests_before = self.client.request_count
                try:
                    self._collect_fixture(link)
                except (ProspectiveCollectionPaused, QuotaPaused) as exc:
                    if isinstance(exc, QuotaPaused):
                        self.stop_reason = exc.reason
                    if evidence is not None:
                        evidence["outcome"] = "interrupted"
                    break
                except Exception as exc:
                    if evidence is not None:
                        evidence.update(outcome="error", error_type=type(exc).__name__)
                    self.failed += 1
                    self.error_logger(
                        f"{self.kind.capitalize()} failed "
                        f"fixture={link.external_id}: "
                        f"{type(exc).__name__}: {exc}"
                    )
                finally:
                    if evidence is not None:
                        evidence["requests"] = self.client.request_count - requests_before
                    if (
                        link.match_id in retry_ids
                        and self.client.request_count > requests_before
                    ):
                        self.retry_attempted += 1

            if self.stop_reason is None:
                self.stop_reason = "completed"

        except (ProspectiveCollectionPaused, QuotaPaused) as exc:
            if isinstance(exc, QuotaPaused):
                self.stop_reason = exc.reason
        finally:
            self._active_kickoff = None
            self.client.close()

        return self.summary()

    def _candidate_links(self):
        min_time = self.now + timedelta(hours=self.hours_min)
        max_time = self.now + timedelta(hours=self.hours_max)

        return (
            ExternalMatchId.objects.filter(
                provider=PROVIDER,
                match__start_timestamp__gte=min_time,
                match__start_timestamp__lte=max_time,
                match__start_timestamp__gt=self.now,
            )
            .select_related("match", "match__season")
            .order_by("match__start_timestamp", "pk")
        )

    @staticmethod
    def _season_key(external_id):
        if not external_id:
            return None

        try:
            league_id, season_year = external_id.split(":", 1)
        except ValueError:
            return None

        if not league_id or not season_year:
            return None
        return league_id, season_year

    def _collect_fixture(self, link):
        kickoff = link.match.start_timestamp
        self._active_kickoff = kickoff

        try:
            if self.kind == "odds":
                raw_data, rows = self._request_all_odds_pages(
                    str(link.external_id)
                )
            else:
                raw_data = self._request(
                    self.config["endpoint"],
                    {"fixture": str(link.external_id)},
                )
                rows = self._response_rows(raw_data)

            captured_at = timezone.now()
            if captured_at >= kickoff:
                raise FixtureNoLongerProspective(
                    "Kickoff reached before snapshot could be saved"
                )

            common = {
                "fixture_id": str(link.external_id),
                "kickoff": kickoff,
                "captured_at": captured_at,
                "hours_to_kickoff": (
                    kickoff - captured_at
                ).total_seconds() / 3600.0,
                "available": bool(rows),
                "raw_data": raw_data,
            }

            if self.kind == "injuries":
                common["injury_count"] = len(rows)
            else:
                bookmaker_count, bet_count = count_odds(rows)
                common.update({
                    "source_updated_at": parse_source_updated_at(rows),
                    "bookmaker_count": bookmaker_count,
                    "bet_count": bet_count,
                })

            if self.kind == "odds":
                for row in rows:
                    fixture = row.get("fixture") or {}
                    if (
                        fixture.get("id") is not None
                        and str(fixture["id"]) != common["fixture_id"]
                    ):
                        raise ValueError("Odds response fixture identity mismatch")
                    if (
                        fixture.get("date") is not None
                        and parse_datetime(fixture["date"]) != kickoff
                    ):
                        raise ValueError("Odds response kickoff mismatch")
                snapshot, outcome = save_odds_observation(link, common)
                evidence = self.candidate_evidence.get(link.match_id)
                if evidence is not None:
                    evidence.update(outcome=outcome, snapshot_id=snapshot.pk,
                                    available=snapshot.available, captured_at=snapshot.captured_at.isoformat(),
                                    bookmaker_count=snapshot.bookmaker_count, bet_count=snapshot.bet_count)
                if outcome == "terminal":
                    self.existing_skipped += 1
                    self.successful_existing_skipped += 1
                    return
                if outcome == "still_empty":
                    self.retry_still_empty += 1
                    return
                if outcome == "promoted":
                    self.retry_promoted += 1
                created = outcome == "created"
            else:
                snapshot, created = self.config["model"].objects.get_or_create(
                    match=link.match,
                    snapshot_label=SNAPSHOT_LABEL,
                    defaults=common,
                )
                if not created:
                    self.existing_skipped += 1
                    return

            self.created += int(created)
            if snapshot.available:
                self.available += 1
            else:
                self.empty += 1

            if self.kind == "odds":
                self.bookmakers_captured += snapshot.bookmaker_count
                self.bet_blocks_captured += snapshot.bet_count
        finally:
            self._active_kickoff = None

    def _request_all_odds_pages(self, fixture_id):
        first = self._request(
            "odds",
            {"fixture": fixture_id},
        )
        pages = [first]
        rows = list(self._response_rows(first))
        current, total = self._paging(first)

        while current < total:
            requested_page = current + 1
            page = self._request(
                "odds",
                {
                    "fixture": fixture_id,
                    "page": requested_page,
                },
            )
            page_current, page_total = self._paging(page)
            if page_current != requested_page or page_total != total:
                raise ValueError(
                    "Inconsistent odds pagination: "
                    f"requested={requested_page}, "
                    f"paging={page.get('paging')}"
                )
            pages.append(page)
            rows.extend(self._response_rows(page))
            current = page_current

        if len(pages) == 1:
            return first, rows

        # Every page is retained verbatim. The response rows are not copied
        # again inside raw_data, avoiding duplicate storage of large markets.
        return {
            "pagination": {
                "current": current,
                "total": total,
                "pages_captured": len(pages),
            },
            "pages": pages,
        }, rows

    @staticmethod
    def _response_rows(data):
        if not isinstance(data, dict):
            raise ValueError("Malformed API response")
        rows = data.get("response")
        if not isinstance(rows, list):
            raise ValueError("Malformed API response list")
        return rows

    @staticmethod
    def _paging(data):
        paging = data.get("paging") or {}
        if not isinstance(paging, dict):
            raise ValueError("Malformed odds paging")

        try:
            current = int(paging.get("current") or 1)
            total = int(paging.get("total") or 1)
        except (TypeError, ValueError) as exc:
            raise ValueError("Malformed odds paging values") from exc

        if current < 1 or total < current:
            raise ValueError("Invalid odds paging range")
        return current, total

    def quota_available(self):
        if self.client.request_count >= self.max_requests:
            self.stop_reason = "max_requests"
            return False

        remaining = getattr(self.client, "daily_remaining", None)
        if remaining is not None and remaining <= self.daily_reserve:
            self.stop_reason = "daily_reserve"
            return False

        return True

    def _ensure_request_available(self):
        if not self.quota_available():
            raise ProspectiveCollectionPaused()

        if (
            self._active_kickoff is not None
            and timezone.now() >= self._active_kickoff
        ):
            raise FixtureNoLongerProspective(
                "Kickoff reached before API request attempt"
            )

    def _request(self, endpoint, params):
        return self.client.get(
            endpoint,
            params,
            use_cache=False,
            before_request=self._ensure_request_available,
        )

    def summary(self):
        model = self.config["model"]
        return {
            **({"candidate_evidence": list(self.candidate_evidence.values()),
                "evidence_version": 2,
                "backlog": backlog_metrics(list(self.candidate_evidence.values()), self.stop_reason)} if self.kind == "odds" else {}),
            "retry_candidates": self.retry_candidates,
            "retry_attempted": self.retry_attempted,
            "retry_promoted": self.retry_promoted,
            "retry_still_empty": self.retry_still_empty,
            "successful_existing_skipped": self.successful_existing_skipped,
            "candidates": self.candidates,
            "created": self.created,
            "available": self.available,
            "empty": self.empty,
            "existing_skipped": self.existing_skipped,
            "coverage_skipped": self.coverage_skipped,
            "failed": self.failed,
            "api_requests": self.client.request_count,
            "daily_remaining": getattr(
                self.client,
                "daily_remaining",
                None,
            ),
            "daily_reserve": self.daily_reserve,
            "stop_reason": self.stop_reason or "completed",
            "snapshots_total": model.objects.count(),
            "available_total": model.objects.filter(available=True).count(),
            "bookmakers_captured": self.bookmakers_captured,
            "bet_blocks_captured": self.bet_blocks_captured,
        }
