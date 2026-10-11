"""Bulk live heartbeat + targeted reconciliation using the existing API-Football collector."""
from datetime import datetime, timedelta, timezone as utc_timezone
from math import ceil

from django.db.models import Max

from football.models import Match, RawMatchData
from data_collector.api_football.global_collector import (
    GlobalApiFootballCollector, HistoricalBackfillPaused,
)
from data_collector.api_football.quota import QuotaPaused



def _live_detail_batch(ids, now, batch_size=20):
    """Rotate fairly over every mapped live fixture, not selected leagues."""
    ordered = sorted(set(str(value) for value in ids), key=lambda x: int(x))
    if not ordered:
        return []
    group_count = ceil(len(ordered) / batch_size)
    slot = int(now.timestamp() // 180) % group_count
    return ordered[slot * batch_size:(slot + 1) * batch_size]


def _detail_budget_allows(quota, now):
    """Protect one possible LIVE heartbeat per remaining 3-minute slot."""
    if quota is None:
        return False
    utc_now = now.astimezone(utc_timezone.utc)
    next_day = (utc_now + timedelta(days=1)).date()
    midnight = datetime.combine(next_day, datetime.min.time(), tzinfo=utc_timezone.utc)
    reserved = ceil((midnight - utc_now).total_seconds() / 180) + 10
    with quota.state() as state:
        if state.get("quota_header_hold"):
            return False
        limit = quota.limits[quota.consumer]
        consumed = state["used"].get(quota.consumer, 0)
        return limit - consumed > reserved


def _live_statistics_due(links, now, *, interval_minutes=45):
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
    due = []
    for link in live:
        state = latest.get(link.match_id)
        timestamp, usable = state if state is not None else (None, False)
        cooldown = interval_minutes if usable else 20
        if timestamp is not None and (now - timestamp).total_seconds() < cooldown * 60:
            continue
        age = (now - timestamp).total_seconds() if timestamp else float("inf")
        due.append((-age, link.match_id, link))
    due.sort(key=lambda t: (t[0], t[1]))
    return due[0][2] if due else None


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

        bulk_row_map = {}
        matched_ids = set()
        has_live = any((link.match.status or "").strip().lower() == "live"
                       for link in links)
        has_due_kickoff = any(
            (link.match.status or "").strip().lower() == "scheduled"
            and link.match.start_timestamp <= now + timedelta(minutes=3)
            for link in links
        )
        if has_live or has_due_kickoff:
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
            and _detail_budget_allows(client.quota, now)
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

        # The bulk /fixtures?live=all endpoint has no timeline. A bounded
        # /fixtures?ids=... request embeds events, lineups and statistics for
        # up to 20 matches. Use only spare requests after status reconciliation.
        # Rotate by 3-minute slot so matches without events are not starved.
        if (
            matched_ids
            and client.request_count < options["max_requests"]
            and detail_budget
            and (int(now.timestamp() // 180) % 3 == 0 or _live_statistics_due(links, now) is None)
            and collector.quota_available()
        ):
            active_live = set(
                Match.objects.filter(
                    pk__in=[by_external[eid].match_id for eid in matched_ids],
                    status__iexact="live",
                ).values_list("pk", flat=True)
            )
            available = [
                eid for eid in matched_ids
                if by_external[eid].match_id in active_live
            ]
            detailed = _live_detail_batch(available, now, collector.BATCH_SIZE)
            if detailed:
                response = collector._request(
                    "fixtures", {"ids": "-".join(detailed)}, use_cache=False
                )
                if not isinstance(response, dict) or not isinstance(response.get("response"), list):
                    raise RuntimeError("LIVE DETAIL: malformed API response")
                if response.get("errors"):
                    raise RuntimeError("LIVE DETAIL: API errors: " + repr(response["errors"]))
                stats["detail_saved"] = collector._store_detail_batch(
                    requested_ids=detailed,
                    data=response,
                )
                log("LIVE DETAIL: matches=%d saved=%d requests=%d" % (
                    len(detailed), stats["detail_saved"], client.request_count
                ))

        # Dedicated statistics endpoint is required: /fixtures?live=all
        # does NOT return its team-statistics payload. Prioritize missing
        # and stale fixtures across every supported league, one per cycle.
        # No extra HTTP unless spare request budget remains after heartbeat.
        if (
            client.request_count < options["max_requests"]
            and detail_budget
            and int(now.timestamp() // 180) % 3 != 0
            and collector.quota_available()
        ):
            target_stats = _live_statistics_due(links, now)
            if target_stats is not None:
                external = str(target_stats.external_id)
                packet = collector._request(
                    "fixtures/statistics", {"fixture": external}, use_cache=False
                )
                response = packet.get("response") if isinstance(packet, dict) else None
                if isinstance(response, list) and len(response) == 2 and not packet.get("errors"):
                    present = [
                        row for row in response
                        if isinstance(row, dict)
                        and isinstance(row.get("statistics"), list)
                        and any(
                            isinstance(x, dict) and x.get("value") is not None
                            for x in row["statistics"]
                        )
                    ]
                    if len(present) == 2:
                        collector._store_raw(
                            target_stats.match,
                            RawMatchData.DataType.STATISTICS,
                            packet,
                        )
                        log("LIVE STATS: match=%s saved=2 teams" % target_stats.match_id)
                    else:
                        # Record a *real* empty provider response to enforce
                        # a cooldown; never fabricate it from /fixtures bulk.
                        collector._store_raw(
                            target_stats.match,
                            RawMatchData.DataType.STATISTICS,
                            packet,
                        )
                        log("LIVE STATS: match=%s unavailable; retry after cooldown" % target_stats.match_id)
                else:
                    log("LIVE STATS: match=%s provider returned no valid data" % target_stats.match_id)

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
