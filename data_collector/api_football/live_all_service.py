"""Bulk live heartbeat + targeted reconciliation using the existing API-Football collector."""
from datetime import datetime, timedelta, timezone as utc_timezone
from math import ceil

from django.db.models import Max

from football.models import Match, RawMatchData
from provider_data.models import ProviderRawSnapshot, ProviderCapabilityCode, ObservationPhase
from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector, HistoricalBackfillPaused,
)
from data_collector.api_football.quota import QuotaPaused
from data_collector.api_football.live_capacity import linked_fixture_rows, plan_capacity

# Keep the real static serializer even when the collector class is mocked.
_subresource_envelope = GlobalApiFootballCollector._subresource_envelope



def _live_detail_batch(ids, now, batch_size=20):
    """Rotate fairly over every mapped live fixture, not selected leagues."""
    ordered = sorted(set(str(value) for value in ids), key=lambda x: int(x))
    if not ordered:
        return []
    group_count = ceil(len(ordered) / batch_size)
    slot = int(now.timestamp() // 180) % group_count
    return ordered[slot * batch_size:(slot + 1) * batch_size]


def _detail_budget_allows(quota, now, reserved_heartbeats=None):
    """Reserve one heartbeat per remaining 2-minute timer window."""
    if quota is None:
        return False
    utc_now = now.astimezone(utc_timezone.utc)
    next_day = (utc_now + timedelta(days=1)).date()
    midnight = datetime.combine(next_day, datetime.min.time(), tzinfo=utc_timezone.utc)
    reserved = (
        ceil((midnight - utc_now).total_seconds() / 120) + 10
        if reserved_heartbeats is None
        else reserved_heartbeats + 10
    )
    with quota.state() as state:
        if state.get("quota_header_hold"):
            return False
        limit = quota.limits[quota.consumer]
        consumed = state["used"].get(quota.consumer, 0)
        return limit - consumed > reserved


def _latest_live_provider_fetches(links, now, capability):
    """Last actual HTTP observation, including empty/identical responses."""
    by_external = {
        str(link.external_id): link.match_id for link in links
    }
    if not by_external:
        return {}
    latest = {}
    records = ProviderRawSnapshot.objects.filter(
        provider__slug="api_football",
        capability=capability,
        external_match_id__in=list(by_external),
        fetched_at__gte=now - timedelta(hours=6),
    ).values_list("external_match_id", "fetched_at")
    for external_id, fetched in records:
        mid = by_external.get(external_id)
        if mid is not None and (mid not in latest or fetched > latest[mid]):
            latest[mid] = fetched
    return latest


def _live_statistics_due(links, now, *, interval_minutes=12):
    """One fair, age-ranked statistics candidate among ALL mapped live fixtures."""
    live = [link for link in links if (link.match.status or "").lower() == "live"]
    if not live:
        return None
    latest = {}
    for match_id, fetched, payload in RawMatchData.objects.filter(
        provider="api_football",
        data_type=RawMatchData.DataType.STATISTICS,
        match_id__in=[link.match_id for link in live],
    ).values_list("match_id", "fetched_at", "data"):
        rows = payload.get("response") if isinstance(payload, dict) else None
        usable = isinstance(rows, list) and len(rows) == 2 and all(
            isinstance(row, dict)
            and isinstance(row.get("statistics"), list)
            and any(
                isinstance(item, dict) and item.get("value") is not None
                for item in row["statistics"]
            )
            for row in rows
        )
        latest[match_id] = (fetched, usable)

    # Immutable snapshots include real negative and identical provider polls.
    # Use their observed-at time for cooldown if the guarded mutable
    # statistics row intentionally retained an older, richer payload.
    for match_id, fetched in _latest_live_provider_fetches(
        live, now, ProviderCapabilityCode.TEAM_MATCH_STATS,
    ).items():
        previous, usable = latest.get(match_id, (None, False))
        if previous is None or fetched > previous:
            latest[match_id] = (fetched, usable)

    due = []
    for link in live:
        state = latest.get(link.match_id)
        timestamp, usable = state if state is not None else (None, False)
        cooldown = interval_minutes if usable else 10
        if timestamp is not None and (now - timestamp).total_seconds() < cooldown * 60:
            continue
        age = (now - timestamp).total_seconds() if timestamp else float("inf")
        due.append((-age, link.match_id, link))
    due.sort(key=lambda t: (t[0], t[1]))
    return due[0][2] if due else None


def _live_subresource_due(links, now, data_type, *, interval_minutes, empty_minutes):
    """Serve the oldest LIVE observation first, independent of league popularity."""
    live = [link for link in links if (link.match.status or "").lower() == "live"]
    if not live:
        return None
    observed = {
        match_id: (fetched_at, payload)
        for match_id, fetched_at, payload in RawMatchData.objects.filter(
            match_id__in=[link.match_id for link in live],
            provider="api_football",
            data_type=data_type,
        ).values_list("match_id", "fetched_at", "data")
    }
    snapshot_capability = {
        RawMatchData.DataType.EVENT: ProviderCapabilityCode.EVENTS,
        RawMatchData.DataType.LINEUPS: ProviderCapabilityCode.LINEUPS,
    }.get(data_type)
    recent = (
        _latest_live_provider_fetches(live, now, snapshot_capability)
        if snapshot_capability else {}
    )
    due = []
    for link in live:
        fetched, payload = observed.get(link.match_id, (None, None))
        actual_fetch = recent.get(link.match_id)
        if actual_fetch is not None and (fetched is None or actual_fetch > fetched):
            fetched = actual_fetch
        rows = payload.get("response") if isinstance(payload, dict) else None
        usable = isinstance(rows, list) and bool(rows)
        delay = interval_minutes if usable else empty_minutes
        age = float("inf") if fetched is None else max(0, (now - fetched).total_seconds())
        if age >= delay * 60:
            due.append((-age, link.match_id, link))
    due.sort(key=lambda item: (item[0], item[1]))
    return due[0][2] if due else None


def _adaptive_detail_slots(live_count, max_requests, used_requests, details_allowed):
    """Bound provider detail calls to load, free cycle room and future heartbeat reserve."""
    if not details_allowed or live_count <= 0:
        return 0
    free = max(0, max_requests - used_requests)
    return min(18, max(2, ceil(live_count / 2)), free)


def _prematch_lineups_due(links, now):
    """Find all upcoming kick-offs lacking confirmed XIs, starting at T-75.

    Poll only API-Football native verified links, never infer a team from its
    name. Full verified lineups are immutable pre-match, while an empty or
    one-sided response is retried at most once per ten minutes. Negative
    HTTP observations are also included in the cooldown.
    """
    eligible = [
        link for link in links
        if (link.match.status or "").lower() == "scheduled"
        and now < link.match.start_timestamp <= now + timedelta(minutes=75)
    ]
    if not eligible:
        return []
    observations = {
        mid: (fetched, payload)
        for mid, fetched, payload in RawMatchData.objects.filter(
            provider="api_football",
            data_type=RawMatchData.DataType.LINEUPS,
            match_id__in=[link.match_id for link in eligible],
        ).values_list("match_id", "fetched_at", "data")
    }
    recent_fetches = _latest_live_provider_fetches(
        eligible, now, ProviderCapabilityCode.LINEUPS,
    )
    due = []
    for link in eligible:
        fetched, payload = observations.get(link.match_id, (None, None))
        rows = payload.get("response") if isinstance(payload, dict) else []
        # Do not poll again once both starting XIs are delivered and saved.
        valid = [
            entry for entry in rows if isinstance(entry, dict)
            and isinstance(entry.get("team"), dict)
            and entry["team"].get("id") is not None
            and isinstance(entry.get("startXI"), list)
            and len(entry["startXI"]) >= 11
        ] if isinstance(rows, list) else []
        if len({str(entry["team"].get("id")) for entry in valid}) >= 2:
            continue
        observed_at = recent_fetches.get(link.match_id)
        if observed_at is not None and (fetched is None or observed_at > fetched):
            fetched = observed_at
        if fetched is not None and now - fetched < timedelta(minutes=10):
            continue
        due.append((link.match.start_timestamp, link.match_id, link))
    due.sort(key=lambda item: (item[0], item[1]))
    return [link for _kickoff, _mid, link in due]

def _prematch_lineup_due(links, now):
    """Compatibility helper for existing callers/tests."""
    due = _prematch_lineups_due(links, now)
    return due[0] if due else None


def _next_live_detail(links, now, *, rotation=0):
    """One quota-bounded dedicated call per slot; no phantom embedded detail."""
    if not links:
        return None
    # Rotate lanes within a high-concurrency tick. Negative provider polls
    # and materialized RAW both count toward each fixture's due cooldown.
    lanes = ("events", "statistics", "lineups", "events", "statistics", "lineups")
    preferred = lanes[(int(now.timestamp() // 120) + rotation) % len(lanes)]
    order = [preferred] + [name for name in ("events", "statistics", "lineups")
                           if name != preferred]
    for lane in order:
        if lane == "statistics":
            link = _live_statistics_due(links, now)
            kind = RawMatchData.DataType.STATISTICS
        elif lane == "lineups":
            kind = RawMatchData.DataType.LINEUPS
            link = _live_subresource_due(
                links, now, kind, interval_minutes=20, empty_minutes=10,
            )
        else:
            kind = RawMatchData.DataType.EVENT
            link = _live_subresource_due(
                links, now, kind, interval_minutes=8, empty_minutes=10,
            )
        if link is not None:
            return link, kind
    return None


def _batch_detail_supported(now):
    """Probe hourly when 20-ID responses omit embedded match detail."""
    previous = (
        ProviderRawSnapshot.objects.filter(
            provider__slug="api_football",
            capability=ProviderCapabilityCode.FIXTURES,
            collector_version="match_center_live_batch_v1",
        )
        .order_by("-fetched_at", "-pk")
        .first()
    )
    if previous is None or now - previous.fetched_at >= timedelta(minutes=30):
        return True
    return bool((previous.metadata or {}).get("batch_embedded"))


def _oldest_live_detail_batch(links, now, batch_size=20):
    """One fair 20-fixture batch; don't starve older games or less popular leagues."""
    known = {
        str(link.external_id): link for link in links
    }
    last = {}
    for external_id, fetched in (
        ProviderRawSnapshot.objects.filter(
            provider__slug="api_football",
            capability=ProviderCapabilityCode.FIXTURES,
            collector_version="match_center_live_batch_v1",
            external_match_id__in=known,
            fetched_at__gte=now - timedelta(hours=6),
        ).values_list("external_match_id", "fetched_at")
    ):
        if external_id not in last or fetched > last[external_id]:
            last[external_id] = fetched
    ordered = sorted(
        known,
        key=lambda ext: (
            ext in last,
            last.get(ext, datetime.min.replace(tzinfo=utc_timezone.utc)),
            int(ext),
        ),
    )
    return ordered[:batch_size]


def _save_embedded_live_details(collector, links, requested, packet):
    """Archive real batch rows and embedded data before materialized projection."""
    from django.db import transaction
    from provider_data.live_observations import record_live_observation

    response = packet.get("response") if isinstance(packet, dict) else None
    if not isinstance(response, list) or packet.get("errors"):
        raise RuntimeError("LIVE BATCH: invalid provider reply; no writes")

    by_external = {str(link.external_id): link for link in links}
    found = {}
    for row in response:
        if not isinstance(row, dict) or not isinstance(row.get("fixture"), dict):
            raise RuntimeError("LIVE BATCH: malformed row; no writes")
        eid = str(row["fixture"].get("id"))
        if eid in found:
            raise RuntimeError("LIVE BATCH: duplicated provider ID; no writes")
        if eid not in requested:
            raise RuntimeError("LIVE BATCH: unexpected provider ID; no writes")
        for name in ("events", "statistics", "lineups", "players"):
            if name in row and (
                not isinstance(row[name], list)
                or any(not isinstance(x, dict) for x in row[name])
            ):
                raise RuntimeError("LIVE BATCH: malformed embedded data; no writes")
        found[eid] = row

    active = set(
        Match.objects.filter(
            pk__in=[by_external[eid].match_id for eid in found],
            status__iexact="live",
        ).values_list("pk", flat=True)
    )
    retained = {
        eid: row for eid, row in found.items()
        if by_external[eid].match_id in active
    }
    if not retained:
        return 0, False

    available = any(
        any(name in row for name in ("events", "statistics", "lineups", "players"))
        for row in retained.values()
    )
    fields = (
        ("events", RawMatchData.DataType.EVENT, ProviderCapabilityCode.EVENTS, "fixtures/events"),
        ("statistics", RawMatchData.DataType.STATISTICS, ProviderCapabilityCode.TEAM_MATCH_STATS, "fixtures/statistics"),
        ("lineups", RawMatchData.DataType.LINEUPS, ProviderCapabilityCode.LINEUPS, "fixtures/lineups"),
        ("players", RawMatchData.DataType.PLAYERS, ProviderCapabilityCode.PLAYER_MATCH_STATS, "fixtures/players"),
    )
    with transaction.atomic():
        for eid, row in retained.items():
            link = by_external[eid]
            record_live_observation(
                provider_slug="api_football", provider_name="API-Football",
                match=link.match, external_match_id=eid,
                capability=ProviderCapabilityCode.FIXTURES,
                endpoint="fixtures", parameters={"ids": "-".join(requested)},
                payload={"response": [row]},
                collector_version="match_center_live_batch_v1",
                metadata={"source_mode": "live_detail_batch", "batch_embedded": available},
            )
            for name, data_type, capability, endpoint in fields:
                if name not in row:
                    continue
                # Derived capability from the *fixtures?ids* HTTP reply.
                # Record its actual request endpoint and params, not a
                # fictitious standalone /fixtures/events request.
                record_live_observation(
                    provider_slug="api_football", provider_name="API-Football",
                    match=link.match, external_match_id=eid,
                    capability=capability, endpoint="fixtures",
                    parameters={"ids": "-".join(requested)},
                    payload=_subresource_envelope(
                        endpoint, eid, row[name],
                    ),
                    collector_version="match_center_live_batch_v1",
                    metadata={
                        "source_mode": "live_detail_batch",
                        "batch_embedded": True,
                    },
                )
        collector._store_detail_batch(
            requested_ids=list(retained),
            data={"response": list(retained.values())},
        )
    return len(retained), available


def run_live_all(*, links, now, options, final_statuses, log):
    """Commit-mode bounded bulk sync; existing --match-ids still use legacy path."""
    collector = GlobalApiFootballCollector(
        cursor=None,
        max_requests=options["max_requests"],
        request_interval=options["request_interval"],
        daily_reserve=options["daily_reserve"],
        logger=log,
    )
    client = collector.client
    stats = dict(bulk_saved=0, targeted_saved=0, detail_saved=0, bulk_rows=0, missing_live=0,
                 targeted_pending=0, requests=0)
    try:
        if client.quota is None or client.quota.consumer != "match_center":
            raise RuntimeError("SAFETY STOP: Match Center must use the shared match_center quota")
        if options["max_requests"] < 1:
            raise RuntimeError("SAFETY STOP: invalid max_requests")

        by_external = {str(link.external_id): link for link in links}
        if len(by_external) != len(links):
            raise RuntimeError("SAFETY STOP: duplicate API-Football external IDs in sync window")
        mids = [link.match_id for link in links]
        latest = dict(
            RawMatchData.objects.filter(
                match_id__in=mids,
                provider="api_football",
                data_type=RawMatchData.DataType.FIXTURE,
            ).values("match_id").annotate(fetched=Max("fetched_at"))
            .values_list("match_id", "fetched")
        ) if mids else {}

        # Forecast today/tomorrow from the canonical fixture calendar.
        # Protect the fixed daily quota instead of increasing global caps.
        with client.quota.state() as ledger:
            used = ledger["used"].get(client.quota.consumer, 0)
        live_now = sum(
            (link.match.status or "").strip().lower() == "live"
            for link in links
        )
        capacity = plan_capacity(
            linked_fixture_rows(now),
            now=now,
            used=used,
            daily_cap=client.quota.limits[client.quota.consumer],
            live_now=live_now,
        )
        log(
            "LIVE CAPACITY: today peak=%d fixtures=%d busy_slots=%d | "
            "tomorrow UTC=%s peak=%d fixtures=%d busy_slots=%d | "
            "remaining=%d interval=%dm reserve=%d detail=%s"
            % (
                capacity.today.peak_simultaneous,
                capacity.today.fixtures,
                capacity.today.busy_slots,
                capacity.tomorrow.day,
                capacity.tomorrow.peak_simultaneous,
                capacity.tomorrow.fixtures,
                capacity.tomorrow.busy_slots,
                capacity.remaining_calls,
                capacity.heartbeat_minutes,
                capacity.reserved_heartbeats,
                capacity.details_allowed,
            )
        )
        bulk_row_map = {}
        matched_ids = set()
        has_live = bool(live_now)
        has_due_kickoff = any(
            (link.match.status or "").strip().lower() == "scheduled"
            and now - timedelta(minutes=10)
            <= link.match.start_timestamp
            <= now + timedelta(minutes=3)
            for link in links
        )
        # Oldest LIVE fixture fetch is the heartbeat watermark. Skip only
        # when *all* current LIVE matches were refreshed recently and no
        # upcoming kickoff needs status reconciliation. A skipped cycle may
        # still spend one spare request on events/statistics/lineups.
        live_fetched = [
            latest.get(link.match_id) for link in links
            if (link.match.status or "").strip().lower() == "live"
        ]
        fresh_all = (
            bool(live_fetched)
            and all(
                fetched is not None
                and (now - fetched).total_seconds() < capacity.heartbeat_minutes * 60
                for fetched in live_fetched
            )
        )
        if (has_live or has_due_kickoff) and not (fresh_all and not has_due_kickoff):
            if not collector.quota_available():
                log("LIVE ALL: quota guard stopped before bulk request")
                return
            data = collector._request("fixtures", {"live": "all"}, use_cache=False)
            if not isinstance(data, dict) or not isinstance(data.get("response"), list):
                raise RuntimeError("LIVE ALL: invalid API response, no writes")
            if data.get("errors"):
                raise RuntimeError("LIVE ALL: API errors: " + repr(data["errors"]))
            stats["bulk_rows"] = len(data["response"])
            for row in data["response"]:
                if not isinstance(row, dict):
                    raise RuntimeError("LIVE ALL: malformed fixture row, no writes")
                fixture = row.get("fixture")
                if not isinstance(fixture, dict) or fixture.get("id") is None:
                    raise RuntimeError("LIVE ALL: fixture without ID, no writes")
                eid = str(fixture["id"])
                if eid in bulk_row_map:
                    raise RuntimeError("LIVE ALL: duplicate provider fixture ID, no writes")
                bulk_row_map[eid] = row

            candidate_ids = [eid for eid in by_external if eid in bulk_row_map]
            # A result sync may finalize a fixture while the HTTP call is in flight.
            active_ids = set(Match.objects.filter(
                pk__in=[by_external[eid].match_id for eid in candidate_ids],
            ).exclude(status__in=final_statuses).values_list("pk", flat=True))
            matched_ids = {
                eid for eid in candidate_ids
                if by_external[eid].match_id in active_ids
            }
            if matched_ids:
                ordered = sorted(matched_ids)
                stats["bulk_saved"] = collector._store_detail_batch(
                    requested_ids=ordered,
                    data={"response": [bulk_row_map[eid] for eid in ordered]},
                )
            log("LIVE ALL: returned=%d mapped=%d saved=%d requests=%d" % (
                stats["bulk_rows"], len(candidate_ids), stats["bulk_saved"],
                client.request_count,
            ))
        else:
            if fresh_all:
                # Already verified by the previous recent provider heartbeat.
                matched_ids = {
                    str(link.external_id) for link in links
                    if (link.match.status or "").strip().lower() == "live"
                }
                log("LIVE ALL: fresh heartbeat; use spare cycle for details")
            else:
                log("LIVE ALL: no live or imminent kickoff; skipping bulk API request")

        def age_seconds(match_id):
            fetched = latest.get(match_id)
            return float("inf") if fetched is None else max(0, (now - fetched).total_seconds())

        # Missed live fixtures come first; 'not in live=all' is NOT proof of FT.
        target = []
        for eid, link in by_external.items():
            if eid in matched_ids:
                continue
            m = link.match
            status = (m.status or "").strip().lower()
            if status in final_statuses:
                continue
            age = age_seconds(m.id)
            if status == "live":
                stats["missing_live"] += 1
                priority, interval = 0, 150
            elif status in ("interrupted", "suspended"):
                priority, interval = 1, 600
            elif m.start_timestamp <= now:
                # Kickoff/late status and finalization verification.
                priority, interval = 2, 180 if m.start_timestamp >= now - timedelta(hours=3) else 600
            elif m.start_timestamp <= now + timedelta(minutes=5):
                priority, interval = 3, 900
            else:
                continue
            if age >= interval:
                # oldest first within each class, never-fetched first
                target.append((priority, -age, m.id, eid))
        target.sort()
        limit = min(collector.BATCH_SIZE, max(1, options["max_fixtures"]))
        batch = [entry[3] for entry in target[:limit]]
        stats["targeted_pending"] = max(0, len(target) - len(batch))
        detail_budget = (
            bool(matched_ids)
            and capacity.details_allowed
            and _detail_budget_allows(
                client.quota, now, capacity.reserved_heartbeats
            )
        )
        # Share a contested second request: one cycle prioritizes missing
        # fixtures, the next refreshes timelines for mapped LIVE matches.
        fallback_turn = int(now.timestamp() // 180) % 2 == 0
        if batch and collector.quota_available() and (fallback_turn or not detail_budget):
            data = collector._request(
                "fixtures", {"ids": "-".join(batch)}, use_cache=False,
            )
            if not isinstance(data, dict) or not isinstance(data.get("response"), list):
                raise RuntimeError("TARGETED: invalid API response, no writes")
            if data.get("errors"):
                raise RuntimeError("TARGETED: API errors: " + repr(data["errors"]))
            rows = {}
            for row in data["response"]:
                if not isinstance(row, dict) or not isinstance(row.get("fixture"), dict):
                    raise RuntimeError("TARGETED: invalid fixture row")
                fid = row["fixture"].get("id")
                if fid is None:
                    raise RuntimeError("TARGETED: missing fixture ID")
                sid = str(fid)
                if sid in rows:
                    raise RuntimeError("TARGETED: duplicate fixture ID")
                rows[sid] = row
            current_active = set(Match.objects.filter(
                pk__in=[by_external[eid].match_id for eid in batch],
            ).exclude(status__in=final_statuses).values_list("pk", flat=True))
            present = [eid for eid in batch if eid in rows and by_external[eid].match_id in current_active]
            missing = [eid for eid in batch if eid not in rows]
            if missing:
                log("TARGETED: provider omitted IDs (retry later): " + ",".join(missing))
            if present:
                stats["targeted_saved"] = collector._store_detail_batch(
                    requested_ids=present,
                    data={"response": [rows[eid] for eid in present]},
                )
            log("TARGETED: requested=%d saved=%d remaining_queue=%d" % (
                len(batch), stats["targeted_saved"], stats["targeted_pending"]
            ))
        elif batch:
            log("TARGETED: deferred/limited fallback; pending=%d" % len(target))

        # Match Center receives up to 20 dedicated prematch XI calls per
        # two-minute cycle. The LIVE scoreboard and missing-live targeted
        # reconciliation run first; leave one request for LIVE detail when
        # available. The existing per-cycle max_requests, verified provider
        # ledger, quota hold and future heartbeat reserves remain authoritative.
        prematch_due = _prematch_lineups_due(links, now)
        # A single dedicated request per two-minute tick makes 40+ active
        # fixtures wait hours for detailed stats and incidents. Allocate
        # bounded P0 detail slots ahead of the pre-match XI queue, while
        # preserving the future-heartbeat reserve and 24-request tick cap.
        live_detail_count = Match.objects.filter(
            pk__in=[by_external[eid].match_id for eid in matched_ids],
            status__iexact="live",
        ).count() if matched_ids else 0
        live_detail_slots = _adaptive_detail_slots(
            live_detail_count, options["max_requests"],
            client.request_count, detail_budget,
        )
        prematch_slots = min(
            20, max(
                0, options["max_requests"] - client.request_count
                - live_detail_slots,
            ),
        )
        log("LIVE DETAIL PLAN: active=%d slots=%d prematch_slots=%d" % (
            live_detail_count, live_detail_slots, prematch_slots,
        ))
        prematch_checked = 0
        for link in prematch_due[:prematch_slots]:
            if not (
                capacity.details_allowed
                and _detail_budget_allows(
                    client.quota, now, capacity.reserved_heartbeats
                )
                and collector.quota_available()
            ):
                log("PREMATCH XI: deferred pending=%d checked=%d requests=%d" % (
                    len(prematch_due) - prematch_checked,
                    prematch_checked, client.request_count,
                ))
                break

            from django.db import transaction
            from provider_data.live_observations import record_live_observation

            eid = str(link.external_id)
            packet = collector._request(
                "fixtures/lineups", {"fixture": eid}, use_cache=False,
            )
            rows = packet.get("response") if isinstance(packet, dict) else None
            if (
                not isinstance(rows, list) or packet.get("errors")
                or any(not isinstance(entry, dict) for entry in rows)
            ):
                raise RuntimeError("PREMATCH LINEUPS: invalid provider reply")

            if Match.objects.filter(
                pk=link.match_id, status__iexact="scheduled",
            ).exists():
                with transaction.atomic():
                    record_live_observation(
                        provider_slug="api_football", provider_name="API-Football",
                        match=link.match, external_match_id=eid,
                        capability=ProviderCapabilityCode.LINEUPS,
                        endpoint="fixtures/lineups", parameters={"fixture": eid},
                        payload=packet,
                        collector_version="match_center_prematch_xi_v2",
                        phase=ObservationPhase.PREMATCH,
                    )
                    collector._store_raw(
                        link.match, RawMatchData.DataType.LINEUPS, packet,
                    )
                stats["detail_saved"] += 1
                prematch_checked += 1
                confirmed_ids = {
                    str(entry["team"]["id"])
                    for entry in rows
                    if isinstance(entry.get("team"), dict)
                    and entry["team"].get("id") is not None
                    and isinstance(entry.get("startXI"), list)
                    and len(entry["startXI"]) >= 11
                }
                log("PREMATCH XI: match=%s rows=%d requests=%d complete=%d" % (
                    link.match_id, len(rows), client.request_count,
                    int(len(confirmed_ids) >= 2),
                ))
        if len(prematch_due) > prematch_checked:
            log("PREMATCH XI QUEUE: due=%d checked=%d pending=%d capacity=%d" % (
                len(prematch_due), prematch_checked,
                len(prematch_due) - prematch_checked, prematch_slots,
            ))

        # One spare request: batch up to 20 detailed LIVE fixtures when
        # embedded subresources exist for this provider plan. If a probe
        # returns only status/score, switch to dedicated endpoints for 30 min.
        # Existing shared quota guard and max_requests=2 remain unchanged.
        if (
            matched_ids
            and client.request_count < options["max_requests"]
            and detail_budget
            and collector.quota_available()
        ):
            live_ids = set(
                Match.objects.filter(
                    pk__in=[by_external[eid].match_id for eid in matched_ids],
                    status__iexact="live",
                ).values_list("pk", flat=True)
            )
            confirmed = [
                by_external[eid] for eid in sorted(matched_ids)
                if by_external[eid].match_id in live_ids
            ]
            for link in confirmed:
                link.match.status = "live"

            if confirmed and _batch_detail_supported(now):
                batch = _oldest_live_detail_batch(
                    confirmed, now, collector.BATCH_SIZE,
                )
                if batch:
                    reply = collector._request(
                        "fixtures", {"ids": "-".join(batch)}, use_cache=False,
                    )
                    saved, embedded = _save_embedded_live_details(
                        collector, confirmed, batch, reply,
                    )
                    stats["detail_saved"] += saved
                    log("LIVE BATCH: ids=%d stored=%d embedded=%s requests=%d" % (
                        len(batch), saved, embedded, client.request_count,
                    ))
            elif confirmed:
                from django.db import transaction
                from provider_data.live_observations import record_live_observation

                # Each accepted response advances its own cooldown before
                # choosing the next verified match. Keep live fixtures fair.
                for rotation in range(live_detail_slots):
                    if (
                        client.request_count >= options["max_requests"]
                        or not _detail_budget_allows(
                            client.quota, datetime.now(utc_timezone.utc),
                            capacity.reserved_heartbeats,
                        )
                        or not collector.quota_available()
                    ):
                        break
                    next_detail = _next_live_detail(
                        confirmed, datetime.now(utc_timezone.utc), rotation=rotation,
                    )
                    if next_detail is None:
                        break
                    link, kind = next_detail
                    capability = {
                        RawMatchData.DataType.EVENT: ProviderCapabilityCode.EVENTS,
                        RawMatchData.DataType.STATISTICS: ProviderCapabilityCode.TEAM_MATCH_STATS,
                        RawMatchData.DataType.LINEUPS: ProviderCapabilityCode.LINEUPS,
                    }[kind]
                    endpoint = {
                        RawMatchData.DataType.EVENT: "fixtures/events",
                        RawMatchData.DataType.STATISTICS: "fixtures/statistics",
                        RawMatchData.DataType.LINEUPS: "fixtures/lineups",
                    }[kind]
                    eid = str(link.external_id)
                    packet = collector._request(
                        endpoint, {"fixture": eid}, use_cache=False,
                    )
                    rows = packet.get("response") if isinstance(packet, dict) else None
                    if (
                        not isinstance(rows, list)
                        or packet.get("errors")
                        or any(not isinstance(x, dict) for x in rows)
                    ):
                        raise RuntimeError("LIVE DETAIL: invalid provider reply")
                    if Match.objects.filter(pk=link.match_id, status__iexact="live").exists():
                        with transaction.atomic():
                            record_live_observation(
                                provider_slug="api_football", provider_name="API-Football",
                                match=link.match, external_match_id=eid,
                                capability=capability, endpoint=endpoint,
                                parameters={"fixture": eid}, payload=packet,
                                collector_version="match_center_live_detail_v2",
                            )
                            collector._store_raw(link.match, kind, packet)
                        stats["detail_saved"] += 1
                        log("LIVE DETAIL: %s match=%s rows=%d requests=%d" % (
                            kind, link.match_id, len(rows), client.request_count,
                        ))

        if stats["missing_live"]:
            log("LIVE ALL: missing_from_bulk=%d (targeted when quota/due permit)" % stats["missing_live"])
        if stats["targeted_pending"]:
            log("LIVE ALL WARNING: targeted backlog=%d; 3-minute guarantee not met" % stats["targeted_pending"])

    except (QuotaPaused, HistoricalBackfillPaused) as exc:
        log("LIVE ALL: quota pause: %s" % exc)
    finally:
        stats["requests"] = client.request_count
        log("LIVE ALL RESULT: bulk_saved=%d targeted_saved=%d detail_saved=%d requests=%d daily_remaining=%s" % (
            stats["bulk_saved"], stats["targeted_saved"], stats["detail_saved"], stats["requests"],
            client.daily_remaining,
        ))
        client.close()
