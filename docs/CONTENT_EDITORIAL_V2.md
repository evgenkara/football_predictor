# Magicscore Content Engine V2 — editorial selection

**Scope:** independent daily allocation of up to **3 vertical videos per destination**:
YouTube Shorts, Facebook Reels, Instagram Reels = **0–9 videos/day**.
No content is published just because a slot exists.

## Editorial slots (Europe/Kyiv)

| Local time | Preferred story | Destinations |
| --- | --- | --- |
| 09:00 | Post-match story / Round in 60, then useful fallback | YouTube, Facebook, Instagram independently |
| 14:00 | Prediction / match preview / form comparison | YouTube, Facebook, Instagram independently |
| 18:00 | Stat Battle / preview / weekend guide | YouTube, Facebook, Instagram independently |

Every destination may pick a different ContentItem. A platform cannot receive the
same ContentItem twice in the same plan. Reuse between destinations is permitted
only when a unique available item cannot be selected. Existing validated render
artifacts are required: missing artifacts mean **no publication**, not a fabricated
placeholder or an unapproved tournament.

## Competition whitelist

* **A:** Top five European leagues, UEFA Champions League, major FIFA/UEFA finals.
* **B:** UEFA Europa/Conference, Ukraine Premier League, selected European cups
  and first divisions, Brazil, Argentina, important national-team cups.
* **C:** MLS, Mexico, Saudi Pro League, Japan J1, Korea K League 1, selected AFC.

Matching is **exact normalized tournament name + country** (not "contains",
never arbitrary league rows). Clubs, reserves, youth leagues and unknown
tournaments cannot enter through default scoring. Editorial scope is independent
from global data collection: this whitelist **does not restrict LIVE or provider
coverage**.

For a verified naming variant not covered by the curated policy, the maintainer
may add the **canonical** Tournament IDs explicitly:

```dotenv
CONTENT_EDITORIAL_TOURNAMENT_EXTRA_IDS=A:12,13;B:22;C:34
```

These numbers are **illustrative only**. First inspect real local DB IDs.
Wrong, duplicate, or nonexistent IDs are rejected. No ID list is required when
the curated exact matches exist in the database.

## Safe local activation and preview

The entire app is **OFF by default**, including Django registration and staff
routes. To opt in, add to the **local workstation environment only**:

```dotenv
MAGICSCORE_CONTENT_ENGINE_ENABLED=1
CONTENT_PLANNING_TIMEZONE=Europe/Kyiv
```

Use an isolated test DB before enabling or migrating a live database. The app
ships 13 existing migrations. For a local environment already vetted to host it:

```bash
.venv/bin/python manage.py check
.venv/bin/python manage.py migrate content_engine --plan
.venv/bin/python manage.py preview_editorial_opportunities --hours 48 --limit 40
.venv/bin/python -m unittest discover -s tests -p 'test_content_editorial_policy.py' -v
```

The preview calls **zero provider endpoints**, writes **zero database rows**,
and prints match IDs/competition IDs used by the whitelist. **Do not** run the
actual migration on a production database until its state is reviewed.

The planner is `content_engine.services.planning.build_daily_content_plan`.
It uses only persisted validated rendered videos and creates reviewable draft
jobs, never bypassing staff review. A fully empty V2 plan raises a controlled
error and rolls back, so the next attempt can succeed after content is rendered.
The existing audio/visual generation remains English; **Russian-language
narration, subtitles and full video-production orchestration are separate
unfinished work**. This change does not claim to produce or publish nine MP4s.
