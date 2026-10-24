#!/usr/bin/env bash
# PR #172 PFL v7: one full local acceptance. No PFL HTTP, no VPS deployment.
set -Eeuo pipefail
umask 077

ROOT=/data/projects/football_predictor
WT=/data/projects/football_predictor_pfl_v7_172
PYTHON="$ROOT/.venv/bin/python"
PIN=9ba5ef1d58b9c093fdf0c02a38fd566bbfa6afac
OUTBOX=/data/projects/.magicscore-pfl-outbox
LOCK=/tmp/magicscore-pfl-postmatch-coverage.lock
stop() { printf 'PFL #172 SAFETY STOP: %s\n' "$*" >&2; exit 1; }

echo '===== 1. VERIFY THE PINNED PFL #172 SOURCE ====='
[[ -x "$PYTHON" && -r "$ROOT/.env" ]] || stop 'Local Python/.env missing'
git -C "$ROOT" fetch origin refs/pull/172/head
git -C "$ROOT" cat-file -e "$PIN^{commit}" || stop 'Pinned code not fetched'
git -C "$ROOT" merge-base --is-ancestor "$PIN" FETCH_HEAD ||
  stop 'PR #172 no longer contains the reviewed fix'
if [[ ! -e "$WT" ]]; then
  git -C "$ROOT" worktree add --detach "$WT" "$PIN"
fi
[[ -e "$WT/.git" ]] || stop 'Isolated worktree missing'
[[ -z "$(git -C "$WT" status --porcelain --untracked-files=no)" ]] ||
  stop 'Dirty tracked worktree'
git -C "$WT" switch --detach "$PIN"
[[ "$(git -C "$WT" rev-parse HEAD)" == "$PIN" ]] || stop 'Wrong source revision'
[[ -e "$WT/.env" ]] || ln -s "$ROOT/.env" "$WT/.env"
export MAGICSCORE_DEV_ENV="$ROOT/.env"
cd "$WT"

echo '===== 2. REGRESSION: PRINT + PFL V1-V7 + WEB + PRODUCT SYNC ====='
"$PYTHON" -B manage.py check
"$PYTHON" -B manage.py test \
  provider_data.test_pfl_postmatch_protocols \
  provider_data.test_pfl_postmatch_events \
  provider_data.test_pfl_postmatch_coverage \
  provider_data.test_pfl_postmatch_bulk_backfill \
  web.test_pfl_official_event_priority \
  predictions.test_product_sync

echo '===== 3. LOCK THE EXISTING PFL WORKER; REPLAY SAVED RAW ONLY ====='
exec 8>"$LOCK"
flock -w 180 8 || stop 'PFL worker lock unavailable'
[[ ! -L "$OUTBOX" ]] || stop 'Unsafe outbox symlink'
mkdir -p -m 0700 "$OUTBOX"
export PFL172_OUTBOX="$OUTBOX"

"$PYTHON" -B manage.py shell <<'PY'
import os
from pathlib import Path
from football.models import RawMatchData
from provider_data.models import ProviderFetchRun, ProviderRawSnapshot
from provider_data.management.commands.recover_pfl_saved_events_v7 import recover
from predictions.services.product_sync import read_product_payload
from web.services.match_center import _verified_pfl_event_rows, build_match_center

outbox = Path(os.environ["PFL172_OUTBOX"])
old = {
    row.match_id: row.data
    for row in RawMatchData.objects.filter(
        provider="pfl_official", data_type="event"
    )
}
assert len(old) >= 57, f"Expected >=57 existing matches, got {len(old)}"
assert sum(len(data["response"]) for data in old.values()) >= 892
runs_before = ProviderFetchRun.objects.filter(provider__slug="pfl_official").count()
raw_before = ProviderRawSnapshot.objects.filter(provider__slug="pfl_official").count()
files_before = set(outbox.glob("pfl-*.json.gz"))

preview = recover(apply=False)
print("PFL V7 PREVIEW:", preview)
assert preview["http"] == 0
assert preview["ready"] >= 1, "Nothing safe to recover; existing data preserved"
result = recover(apply=True, output_dir=str(outbox))
print("PFL V7 APPLIED:", result)
assert result["http"] == 0
assert result["saved"] == preview["ready"] >= 1
assert ProviderFetchRun.objects.filter(
    provider__slug="pfl_official"
).count() == runs_before
assert ProviderRawSnapshot.objects.filter(
    provider__slug="pfl_official"
).count() == raw_before

after = {
    row.match_id: row.data
    for row in RawMatchData.objects.filter(
        provider="pfl_official", data_type="event"
    )
}
assert all(after[mid] == data for mid, data in old.items()),     "Previously approved PFL events unexpectedly changed"
new_ids = set(after) - set(old)
assert new_ids == set(result["recovered_match_ids"])
assert len(new_ids) == result["saved"]
for mid in sorted(new_ids):
    item = RawMatchData.objects.select_related("match").get(
        match_id=mid, provider="pfl_official", data_type="event"
    )
    data = item.data
    assert data["_source"]["source_normalizer"] == "pfl_postmatch_timeline_v7"
    assert len(_verified_pfl_event_rows(item.match)) == len(data["response"]) > 0
    center = build_match_center(item.match)
    assert center["events_source"] in ("pfl_official", "api_football")
    print("V7 MATCH RECOVERED:", mid, "events", len(data["response"]),
          "selected", center["events_source"])

for filename in result["delta_packages"]:
    p = Path(filename)
    assert p.is_file() and p not in files_before
    payload = read_product_payload(str(p))
    assert payload["schema_version"] == 5
    matches = {r["id"] for r in payload["sections"]["football.Match"]["rows"]}
    event_rows = [
        row for row in payload["sections"]["football.RawMatchData"]["rows"]
        if row["provider"] == "pfl_official" and row["data_type"] == "event"
    ]
    assert 1 <= len(matches) <= 2
    assert {row["match_id"] for row in event_rows} == matches
    assert all(row["data"]["_source"]["source_normalizer"] ==
               "pfl_postmatch_timeline_v7" for row in event_rows)

again = recover(apply=True, output_dir=str(outbox))
assert again["saved"] == 0 and not again["delta_packages"]
lineups = set(RawMatchData.objects.filter(
    provider="pfl_official", data_type="lineups"
).values_list("match_id", flat=True))
remaining = sorted(lineups - set(after))
print("PFL #172 PASS: old_matches", len(old),
      "all_matches", len(after),
      "all_events", sum(len(v["response"]) for v in after.values()),
      "new_matches", len(new_ids), "unresolved", remaining)
print("PFL #172: PROVIDER_HTTP=0; VPS_UNTOUCHED=1; LOCAL_PACKAGES_ONLY=1")
PY
