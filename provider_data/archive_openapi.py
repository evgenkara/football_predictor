"""BSD OpenAPI path-template discovery, retained as the source changes.

A template is only invoked if every required path/query parameter has a
verified value. No arbitrary name/entity matching or guessed resource IDs.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache

from provider_data.archive_models import ProviderArchiveReceipt


_ROOTS = {
    "event": "events",
    "team": "teams",
    "player": "players",
    "manager": "managers",
    "referee": "referees",
    "venue": "venues",
    "league": "leagues",
    "tv": "tv-channels",
    "prediction": "predictions",
}


@lru_cache(maxsize=4)
def _paths_from_receipt(pk, raw):
    import gzip
    try:
        schema = json.loads(gzip.decompress(raw))
    except (OSError, ValueError, TypeError):
        return {}
    return schema.get("paths") or {} if isinstance(schema, dict) else {}


def template_paths(provider):
    row = ProviderArchiveReceipt.objects.filter(
        provider=provider, endpoint="/__openapi__", http_status=200,
    ).order_by("-pk").values_list("pk", "raw_body_gzip").first()
    if not row:
        return {}
    return _paths_from_receipt(row[0], bytes(row[1]))


def discover_entity_gets(provider, kind, native_id, add):
    root = _ROOTS.get(kind)
    if not root or not isinstance(native_id, int) or native_id <= 0:
        return 0
    prefix = f"/api/v2/{root}/"
    count = 0
    for template, operations in template_paths(provider).items():
        if not isinstance(template, str) or not template.startswith(prefix):
            continue
        if not isinstance(operations, dict):
            continue
        get = operations.get("get")
        if not isinstance(get, dict):
            continue
        suffix = template[len(prefix):]
        match = re.fullmatch(r"\{[A-Za-z_][A-Za-z0-9_]*\}/([^{}]*)", suffix)
        if match is None:
            continue
        params = (operations.get("parameters") or []) + (get.get("parameters") or [])
        if any(isinstance(p, dict) and p.get("in") == "query"
               and p.get("required") for p in params):
            continue
        actual = f"/{root}/{native_id}/" + match.group(1)
        add(actual, kind=kind, rid=native_id)
        count += 1
    return count
