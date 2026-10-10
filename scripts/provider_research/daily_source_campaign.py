#!/usr/bin/env python3
"""Bounded RAW-only research collector for Highlightly and GOAL API.

This command is deliberately usable only with an explicit ``--execute`` flag.
Every response is retained alongside a sanitized request ledger and a
resumable checkpoint. GOAL additionally writes request reservations to the
shared Django quota ledger before transport; it never writes domain data.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


DEFAULT_OUTPUT = Path("/data/staging/magicscore_provider_v22") / (
    "daily_research_" + datetime.now().astimezone().date().isoformat()
)
DEFAULT_ENV = Path("/data/projects/football_predictor/.env")
SAFE_HEADERS = {
    "content-type",
    "date",
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
    "x-ratelimit-type",
    "x-ratelimit-requests-limit",
    "x-ratelimit-requests-remaining",
}

HIGHLIGHTLY_TARGETS = (
    (110563, "Argentina", "Primera Nacional", 2020),
    (110563, "Argentina", "Primera Nacional", 2026),
    (62056, "Brazil", "Serie B", 2020),
    (62056, "Brazil", "Serie B", 2026),
    (64609, "Brazil", "Serie C", 2026),
    (205024, "Colombia", "Primera B", 2026),
    (227150, "Chile", "Primera B", 2026),
    (37377, "England", "National League", 2020),
    (120775, "Spain", "Segunda Division", 2020),
    (285018, "Ukraine", "Persha Liga", 2020),
)

GOAL_TARGETS = (
    ("cmr77dvtd009arx06r01ub8mw", "41", "Argentina", "Primera Nacional"),
    ("cmr77dvww00bgrx06cb9fmnv0", "75", "Brazil", "Serie B"),
    ("cmr77dvxw00earx06esy4oem6", "79", "Brazil", "Serie C"),
    ("cmr77dvv600asrx06y051mw74", "517", "Colombia", "Primera B"),
    ("cmr77dvvi00axrx06sjsji50a", "116", "Chile", "Primera B"),
    ("cmr77dvkr005hrx068xaahpuh", "153", "England", "Championship"),
    ("cmr77dvkr005lrx061tywzotk", "154", "England", "League One"),
    ("cmr77dvks005srx0690qr2qya", "151", "England", "National League"),
    ("cmr77dvnt006orx06io7l06lv", "301", "Spain", "Segunda Division"),
    ("cmr77dwdf00j0rx06fq8i1i8a", "324", "Ukraine", "Persha Liga"),
    ("cmr77dwyu00ovrx063ml0lzfm", "334", "Uruguay", "Segunda Division"),
    ("cmr77dvvu00b6rx06w6hoiwiu", "258", "Peru", "Segunda Division"),
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load_env(path: Path) -> dict[str, str]:
    """Parse dotenv without evaluating shell metacharacters."""
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8", errors="strict").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def nonempty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, (str, list, dict)):
        return bool(value)
    return True


def payload_data(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload:
        return payload.get("data")
    return payload


def rows(payload: Any) -> list[dict[str, Any]]:
    value = payload_data(payload)
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        return [value]
    return []


def first_value(item: dict[str, Any], names: Iterable[str]) -> Any:
    for name in names:
        value = item.get(name)
        if value not in (None, ""):
            return value
    return None


def match_id(item: dict[str, Any]) -> str:
    return str(first_value(item, ("id", "fixtureId", "matchId", "fixture_id")) or "")


def match_api_id(item: dict[str, Any]) -> str:
    return str(first_value(item, ("apiId", "fixtureApiId", "match_api_id")) or "")


def is_finished(item: dict[str, Any]) -> bool:
    state = item.get("state")
    if isinstance(state, dict):
        state = state.get("description") or state.get("name")
    state = str(state or item.get("status") or item.get("matchStatus") or "").casefold()
    return any(token in state for token in ("finish", "after_", "full time", "ended"))


def discover_ids(payload: Any) -> dict[str, list[str]]:
    found: dict[str, set[str]] = defaultdict(set)

    def walk(value: Any, parent: str = "") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                lowered = key.casefold()
                if child not in (None, "") and not isinstance(child, (dict, list)):
                    if lowered in {"id", "fixtureid", "matchid"}:
                        found[parent or "id"].add(str(child))
                    elif lowered in {"apiid", "fixtureapiid"}:
                        found["api_id"].add(str(child))
                walk(child, lowered)
        elif isinstance(value, list):
            for child in value:
                walk(child, parent)

    walk(payload)
    return {key: sorted(value)[:500] for key, value in sorted(found.items())}


class StopProvider(RuntimeError):
    pass


class Collector:
    def __init__(
        self,
        *,
        provider: str,
        api_key: str,
        output: Path,
        hard_limit: int,
        timeout: float,
        sleep_seconds: float,
        quota_backend=None,
        max_raw_bytes: int = 25 * 1024 * 1024,
    ):
        self.provider = provider
        self.api_key = api_key
        self.output = output / provider
        self.raw_dir = self.output / "raw"
        self.checkpoint_path = self.output / "checkpoint.json"
        self.ledger_path = self.output / "request_ledger.ndjson"
        self.summary_path = self.output / "collection_summary.json"
        self.hard_limit = hard_limit
        self.timeout = timeout
        self.sleep_seconds = sleep_seconds
        self.quota_backend = quota_backend
        self.max_raw_bytes = max_raw_bytes
        self.base_url = (
            "https://soccer.highlightly.net"
            if provider == "highlightly"
            else "https://api.goal-api.com/v1"
        )
        self.checkpoint = self._load_checkpoint()
        self.completed: set[str] = set(self.checkpoint.get("completed", []))
        self.requests_used = int(self.checkpoint.get("requests_used", 0))
        self.quota_limit = self.checkpoint.get("quota_limit")
        self.quota_remaining = self.checkpoint.get("quota_remaining")
        self.quota_reset = self.checkpoint.get("quota_reset")
        self.halted_reason = ""
        self.responses: list[dict[str, Any]] = []
        self.cached: dict[str, dict[str, Any]] = self._load_cached_ledger()
        self.raw_bytes_used = sum(
            int(record.get("payload_size_bytes") or 0)
            for record in self.cached.values()
        )
        self.candidates: dict[str, dict[str, Any]] = {}
        self.raw_dir.mkdir(parents=True, exist_ok=True)

    def _load_cached_ledger(self) -> dict[str, dict[str, Any]]:
        cached: dict[str, dict[str, Any]] = {}
        if not self.ledger_path.exists():
            return cached
        for line in self.ledger_path.read_text(encoding="utf-8").splitlines():
            if not line:
                continue
            record = json.loads(line)
            key = json.dumps(
                [record["endpoint"], sorted((record.get("params") or {}).items())],
                separators=(",", ":"),
            )
            cached[hashlib.sha256(key.encode()).hexdigest()] = record
        return cached

    def _load_checkpoint(self) -> dict[str, Any]:
        if not self.checkpoint_path.exists():
            return {"version": 1, "provider": self.provider, "completed": []}
        value = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        if value.get("provider") != self.provider:
            raise RuntimeError(f"checkpoint provider mismatch: {self.checkpoint_path}")
        return value

    def _save_checkpoint(self) -> None:
        atomic_json(
            self.checkpoint_path,
            {
                "version": 1,
                "provider": self.provider,
                "updated_at": utc_now(),
                "requests_used": self.requests_used,
                "hard_limit": self.hard_limit,
                "quota_limit": self.quota_limit,
                "quota_remaining": self.quota_remaining,
                "quota_reset": self.quota_reset,
                "halted_reason": self.halted_reason,
                "completed": sorted(self.completed),
            },
        )

    def _headers(self) -> dict[str, str]:
        if self.provider == "highlightly":
            return {"x-rapidapi-key": self.api_key, "Accept": "application/json"}
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
            "User-Agent": "Magicscore-Provider-Research/2.2",
        }

    def _quota_from_headers(self, headers: dict[str, str]) -> tuple[Any, Any, Any]:
        if self.provider == "highlightly":
            return (
                headers.get("x-ratelimit-requests-limit"),
                headers.get("x-ratelimit-requests-remaining"),
                None,
            )
        return (
            headers.get("x-ratelimit-limit"),
            headers.get("x-ratelimit-remaining"),
            headers.get("x-ratelimit-reset"),
        )

    def _can_request(self) -> bool:
        if self.raw_bytes_used >= self.max_raw_bytes:
            self.halted_reason = "raw_byte_limit_reached"
            return False
        if self.requests_used >= self.hard_limit:
            self.halted_reason = "hard_limit_reached"
            return False
        if self.requests_used and self.quota_remaining is None:
            self.halted_reason = "quota_unknown"
            return False
        if self.quota_remaining is not None and int(self.quota_remaining) <= 0:
            self.halted_reason = "quota_exhausted"
            return False
        return True

    def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        capability: str,
        external_match_id: str = "",
        external_tournament_id: str = "",
    ) -> tuple[int, Any] | None:
        params = {str(k): v for k, v in (params or {}).items() if v is not None}
        key = json.dumps([path, sorted(params.items())], separators=(",", ":"))
        request_hash = hashlib.sha256(key.encode()).hexdigest()
        if request_hash in self.completed:
            record = self.cached.get(request_hash)
            if not record:
                # Fail closed: a checkpoint without its immutable ledger/RAW
                # cannot be safely replayed or recollected on the same quota.
                self.halted_reason = "checkpoint_ledger_mismatch"
                raise StopProvider(self.halted_reason)
            payload = None
            try:
                payload = json.loads(Path(record["raw_path"]).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                pass
            return int(record["http_status"]), payload
        if not self._can_request():
            raise StopProvider(self.halted_reason)

        receipt = None
        if self.provider == "goal_api":
            if self.quota_backend is None:
                self.halted_reason = "shared_quota_backend_required"
                raise StopProvider(self.halted_reason)
            try:
                receipt = self.quota_backend.reserve(
                    path,
                    params=params,
                    source="daily_source_campaign_v2",
                    metadata={
                        "campaign_output": str(self.output),
                        "capability": capability,
                        "external_match_id": external_match_id,
                        "external_tournament_id": external_tournament_id,
                    },
                )
            except Exception as exc:
                from provider_data.services.goal_quota import GoalQuotaDuplicate
                from provider_data.services.quota import QuotaDenied

                if isinstance(exc, GoalQuotaDuplicate):
                    self.halted_reason = "shared_quota_duplicate_without_local_raw"
                elif isinstance(exc, QuotaDenied):
                    self.halted_reason = f"shared_quota:{exc.reason}"
                else:
                    self.halted_reason = f"shared_quota_error:{type(exc).__name__}"
                self._save_checkpoint()
                raise StopProvider(self.halted_reason) from exc

        url = self.base_url + "/" + path.lstrip("/")
        if params:
            url += "?" + urlencode(params, doseq=True)
        request = Request(url, headers=self._headers(), method="GET")
        started = utc_now()
        remaining_raw_bytes = self.max_raw_bytes - self.raw_bytes_used
        try:
            with urlopen(request, timeout=self.timeout) as response:
                status = int(response.status)
                body = response.read(remaining_raw_bytes + 1)
                source_headers = response.headers
        except HTTPError as exc:
            status = int(exc.code)
            body = exc.read(remaining_raw_bytes + 1)
            source_headers = exc.headers
        except (URLError, TimeoutError) as exc:
            if receipt is not None:
                self.quota_backend.record_uncertain(receipt, exc)
            self.halted_reason = f"network_error:{type(exc).__name__}"
            self._save_checkpoint()
            raise StopProvider(self.halted_reason) from exc

        self.requests_used += 1
        truncated = len(body) > remaining_raw_bytes
        if truncated:
            body = body[:remaining_raw_bytes]
        self.raw_bytes_used += len(body)
        safe_headers = {
            str(k).lower(): str(v)
            for k, v in source_headers.items()
            if str(k).lower() in SAFE_HEADERS
        }
        try:
            payload = json.loads(body.decode("utf-8")) if body else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if receipt is not None:
            self.quota_backend.record_response(
                receipt,
                SimpleNamespace(
                    status_code=status,
                    payload=payload,
                    raw_body=body,
                    headers=safe_headers,
                ),
            )
        limit, remaining, reset = self._quota_from_headers(safe_headers)
        if limit is not None:
            self.quota_limit = int(limit)
        if remaining is not None:
            self.quota_remaining = int(remaining)
        else:
            self.quota_remaining = None
        if reset is not None:
            self.quota_reset = str(reset)

        sequence = self.requests_used
        stem = f"{sequence:04d}_{capability}_{request_hash[:12]}"
        raw_path = self.raw_dir / f"{stem}.json"
        raw_path.write_bytes(body)
        metadata_path = self.raw_dir / f"{stem}.meta.json"
        content_sha = hashlib.sha256(body).hexdigest()
        metadata = {
            "provider": self.provider,
            "fetched_at": started,
            "method": "GET",
            "endpoint": "/" + path.lstrip("/"),
            "params": params,
            "http_status": status,
            "capability": capability,
            "external_match_id": external_match_id,
            "external_tournament_id": external_tournament_id,
            "response_headers": safe_headers,
            "content_sha256": content_sha,
            "payload_size_bytes": len(body),
            "truncated": truncated,
            "external_ids": discover_ids(payload),
            "raw_path": str(raw_path),
            "quota_reservation_id": (
                receipt.reservation.pk if receipt is not None else None
            ),
            "quota_cost_units": 1 if receipt is not None else None,
        }
        atomic_json(metadata_path, metadata)
        with self.ledger_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(metadata, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

        self.completed.add(request_hash)
        self.responses.append({**metadata, "payload": payload})
        self.cached[request_hash] = metadata
        self._save_checkpoint()

        if truncated:
            self.halted_reason = "raw_byte_limit_exceeded"
            self._save_checkpoint()
            raise StopProvider(self.halted_reason)

        if status in (401, 403):
            self.halted_reason = f"authentication_stopped:{status}"
            self._save_checkpoint()
            raise StopProvider(self.halted_reason)
        if status == 429:
            self.halted_reason = f"rate_limited:retry_after={safe_headers.get('retry-after', 'unknown')}"
            self._save_checkpoint()
            raise StopProvider(self.halted_reason)
        if self.quota_remaining is None:
            self.halted_reason = "quota_headers_missing"
            self._save_checkpoint()
            raise StopProvider(self.halted_reason)

        time.sleep(self.sleep_seconds)
        return status, payload

    def quota_probe(self) -> None:
        if self.requests_used:
            if self.quota_remaining is None:
                raise StopProvider("resumed_checkpoint_has_unknown_quota")
            return
        if self.provider == "highlightly":
            self.get("/leagues", params={"limit": 1, "offset": 0}, capability="quota_probe")
        else:
            self.get("/leagues", params={"limit": 1, "offset": 0}, capability="quota_probe")
        if self.quota_limit is None or self.quota_remaining is None:
            raise StopProvider("quota_unknown_after_probe")
        if self.quota_limit > self.hard_limit:
            # The campaign is bounded by the user-approved free-plan ceiling,
            # even if the credential is unexpectedly attached to a larger plan.
            self.quota_limit = self.hard_limit
            self._save_checkpoint()

    def collect_highlightly(self) -> None:
        pools: dict[tuple[int, int], list[dict[str, Any]]] = {}
        capabilities = (
            ("detail", "/matches/{id}"),
            ("statistics", "/statistics/{id}"),
            ("lineups", "/lineups/{id}"),
            ("player_box_score", "/box-score/{id}"),
        )
        productivity: Counter[tuple[int, int]] = Counter()
        for league_id, country, league, season in HIGHLIGHTLY_TARGETS:
            result = self.get(
                "/matches",
                params={"leagueId": league_id, "season": season, "limit": 100, "offset": 0},
                capability="fixtures",
                external_tournament_id=str(league_id),
            )
            if result is None:
                continue
            status, payload = result
            match_rows = rows(payload) if status == 200 else []
            finished = [item for item in match_rows if is_finished(item)]
            pools[(league_id, season)] = finished
            for item in finished:
                self.candidates.setdefault(match_id(item), item)
            if not finished:
                continue
            selected = finished[-1]
            selected_id = match_id(selected)
            for capability, template in capabilities:
                response = self.get(
                    template.format(id=selected_id),
                    capability=capability,
                    external_match_id=selected_id,
                    external_tournament_id=str(league_id),
                )
                if response and response[0] == 200 and nonempty(payload_data(response[1])):
                    productivity[(league_id, season)] += 1

        # Allocate the remaining budget to proven productive league/seasons.
        ordered = sorted(pools, key=lambda key: (-productivity[key], key))
        selected_already = {
            record["external_match_id"]
            for record in self.responses
            if record["external_match_id"]
        }
        for key in ordered:
            if productivity[key] == 0:
                continue
            league_id, _season = key
            for item in reversed(pools[key]):
                selected_id = match_id(item)
                if not selected_id or selected_id in selected_already:
                    continue
                for capability, template in capabilities:
                    if not self._can_request():
                        raise StopProvider(self.halted_reason)
                    self.get(
                        template.format(id=selected_id),
                        capability=capability,
                        external_match_id=selected_id,
                        external_tournament_id=str(league_id),
                    )
                selected_already.add(selected_id)

    def collect_goal(self) -> None:
        pools: dict[str, list[dict[str, Any]]] = defaultdict(list)
        target_meta: dict[str, tuple[str, str, str]] = {}
        # Three pages per heterogeneous target establish depth with only 36
        # discovery requests and provide a broad, deduplicated candidate pool.
        for league_id, api_id, country, league in GOAL_TARGETS:
            target_meta[league_id] = (api_id, country, league)
            for offset in (0, 100, 200):
                result = self.get(
                    f"/leagues/{league_id}/fixtures",
                    params={"limit": 100, "offset": offset},
                    capability="fixtures",
                    external_tournament_id=league_id,
                )
                if result and result[0] == 200:
                    for item in rows(result[1]):
                        if is_finished(item):
                            pools[league_id].append(item)
                            self.candidates.setdefault(match_id(item), item)

        capabilities = (
            ("statistics", "/fixtures/{id}/statistics"),
            ("lineups", "/fixtures/{id}/lineups"),
            ("events", "/fixtures/{id}/events"),
        )
        productive: dict[str, list[str]] = defaultdict(list)
        # One diagnostic match per target and capability.
        for league_id, candidates in pools.items():
            if not candidates:
                continue
            selected_id = match_id(candidates[0])
            for capability, template in capabilities:
                response = self.get(
                    template.format(id=selected_id),
                    capability=capability,
                    external_match_id=selected_id,
                    external_tournament_id=league_id,
                )
                if response and response[0] == 200 and nonempty(payload_data(response[1])):
                    productive[league_id].append(capability)

        selected_already = {
            record["external_match_id"]
            for record in self.responses
            if record["external_match_id"]
        }
        ordered = sorted(pools, key=lambda key: (-len(productive[key]), key))
        made_progress = True
        while self._can_request() and made_progress:
            made_progress = False
            for league_id in ordered:
                supported = set(productive[league_id])
                if not supported:
                    continue
                candidate = next(
                    (item for item in pools[league_id] if match_id(item) not in selected_already),
                    None,
                )
                if candidate is None:
                    continue
                selected_id = match_id(candidate)
                for capability, template in capabilities:
                    if capability not in supported:
                        continue
                    if not self._can_request():
                        raise StopProvider(self.halted_reason)
                    self.get(
                        template.format(id=selected_id),
                        capability=capability,
                        external_match_id=selected_id,
                        external_tournament_id=league_id,
                    )
                selected_already.add(selected_id)
                made_progress = True

    def write_summary(self) -> None:
        records = []
        if self.ledger_path.exists():
            records = [json.loads(line) for line in self.ledger_path.read_text(encoding="utf-8").splitlines() if line]
        statuses = Counter(str(item["http_status"]) for item in records)
        capabilities = Counter(item["capability"] for item in records)
        external_matches = {item["external_match_id"] for item in records if item["external_match_id"]}
        external_tournaments = {
            item["external_tournament_id"] for item in records if item["external_tournament_id"]
        }
        atomic_json(
            self.summary_path,
            {
                "provider": self.provider,
                "generated_at": utc_now(),
                "requests_used": len(records),
                "hard_limit": self.hard_limit,
                "quota_limit": self.quota_limit,
                "quota_remaining": self.quota_remaining,
                "quota_reset": self.quota_reset,
                "halted_reason": self.halted_reason,
                "http_statuses": dict(sorted(statuses.items())),
                "requests_by_capability": dict(sorted(capabilities.items())),
                "unique_external_matches_with_detail_calls": len(external_matches),
                "unique_external_tournaments": len(external_tournaments),
                "raw_responses": len(records),
            },
        )

    def run(self) -> None:
        try:
            self.quota_probe()
            if self.provider == "highlightly":
                self.collect_highlightly()
            else:
                self.collect_goal()
        except StopProvider as exc:
            if not self.halted_reason:
                self.halted_reason = str(exc)
        finally:
            self._save_checkpoint()
            self.write_summary()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("highlightly", "goal_api", "all"), default="all")
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--highlightly-hard-limit", type=int, default=100)
    parser.add_argument("--goal-hard-limit", type=int, default=1000)
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--sleep", type=float, default=0.12)
    parser.add_argument("--max-raw-bytes", type=int, default=25 * 1024 * 1024)
    parser.add_argument("--execute", action="store_true")
    return parser.parse_args(argv)


def shared_goal_quota_backend():
    """Initialize Django without evaluating the production dotenv as shell."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()
    from provider_data.models import Provider
    from provider_data.services.goal_quota import GoalQuotaCoordinator

    provider = Provider.objects.get(slug="goal_api", is_enabled=True)
    return GoalQuotaCoordinator(provider)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    if not (1 <= args.highlightly_hard_limit <= 100):
        raise SystemExit("--highlightly-hard-limit must be in 1..100")
    if not (1 <= args.goal_hard_limit <= 1000):
        raise SystemExit("--goal-hard-limit must be in 1..1000")
    if not (1024 <= args.max_raw_bytes <= 100 * 1024 * 1024):
        raise SystemExit("--max-raw-bytes must be in 1024..104857600")
    if not args.execute:
        print("dry-run: add --execute to make bounded provider requests", file=sys.stderr)
        return 2

    env = load_env(args.env_file)
    providers = ("highlightly", "goal_api") if args.provider == "all" else (args.provider,)
    args.output_root.mkdir(parents=True, exist_ok=True)
    lock_path = args.output_root / ".campaign.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_handle:
        try:
            fcntl.flock(lock_handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("another campaign process holds the lock")

        for provider in providers:
            env_name = "HIGHLIGHTLY_API_KEY" if provider == "highlightly" else "GOAL_API_KEY"
            api_key = env.get(env_name, "").strip()
            if not api_key:
                print(f"{provider}: credential absent; source stopped", file=sys.stderr)
                continue
            collector = Collector(
                provider=provider,
                api_key=api_key,
                output=args.output_root,
                hard_limit=(args.highlightly_hard_limit if provider == "highlightly" else args.goal_hard_limit),
                timeout=args.timeout,
                sleep_seconds=args.sleep,
                quota_backend=(
                    shared_goal_quota_backend()
                    if provider == "goal_api"
                    else None
                ),
                max_raw_bytes=args.max_raw_bytes,
            )
            collector.run()
            print(
                json.dumps(
                    {
                        "provider": provider,
                        "requests_used": collector.requests_used,
                        "remaining": collector.quota_remaining,
                        "reset": collector.quota_reset,
                        "halted_reason": collector.halted_reason,
                    },
                    sort_keys=True,
                )
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
