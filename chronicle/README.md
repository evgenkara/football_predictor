# Magicscore chronicle and community drafts

`ChronicleEntry` stores each project event once. Its `facts` and `metrics` are
canonical, language-independent data. The title and description describe the
event for internal inspection; rendered forum copy belongs in `CommunityDraft`.

`CommunityPlatform` supplies default language and style. A `CommunityThread`
can override either one, so threads on the same platform can serve different
audiences. `build_community_context(entry, thread)` returns the canonical event
and the target thread's effective language, style, platform, acquisition code,
facts, and metrics. The draft generator composes native content for that
audience from this context rather than translating another community's draft.

`CommunityDraft` stores one publication record per event and thread. Language
and style are stored on the draft to record what was used. The database rejects
a second draft for the same event and thread. Publication status and external
URL are managed separately; generation does not publish.

Run `python manage.py seed_magicscore_community` after applying migrations to
create the seven initial platforms. The command does not create threads or
overwrite existing platform records. Set thread URLs and platform link policies
after checking each community's current rules.

## Automatic milestones

`python manage.py collect_magicscore_chronicle --dry-run` previews event keys
without writing. Run without `--dry-run` to create reached milestones. Repeated
runs keep the original entry through the unique `event_key` constraint. The
command reports errors per collector and exits with an error if any source fails.

The prediction settled, Express Shadow settled, and Telegram customer milestone
collectors explicitly create PUBLIC entries. Other automatic and manual events
remain INTERNAL by default unless explicitly marked otherwise. A normal run
upgrades existing INTERNAL milestones to PUBLIC only when their event key and
collector provenance and stable milestone facts match. It changes only
`visibility`, preserves the original event data, and reports these rows as
`updated` rather than `created`. `--dry-run` reports them as `would_update`
without writing.

Prediction milestones use settled `PROSPECTIVE` snapshots for the current
Magicscore model version. Express milestones use the same frozen-leg settlement
logic and strategy identifiers as `report_magicscore_express_shadow`. Telegram
milestones use the customer query from product analytics, which excludes both
the administrator flag and its legacy administrator record. Subscriber milestones
count registered customers, including those currently inactive.

Threshold facts record the milestone and the count seen at collection. Metrics
labelled `current_*_snapshot` describe all records available at collection,
not performance at the earlier threshold. A historical crossing time is used
only when every relevant settlement timestamp exists; otherwise collection
time is used and `crossing_time_known` is false. Use
`chronicle.services.collector.record_release(...)` for deliberate, idempotent
release entries.

## Deterministic community draft generation

`ChronicleEntry` is the canonical fact record. `CommunityDraft` is publication
copy adapted for one active `CommunityThread`; no draft is published by this
service. The generator calls `build_community_context(...)`, uses the thread's
`effective_language` and `effective_style_profile`, and renders a native
rule-based post. This v1 makes wording and provenance inspectable before an LLM
is considered. An eventual LLM renderer should consume the same context and
write only a draft subject to the same status protections.

Supported styles are `uabets_ru`, `reddit_algobetting_en`,
`reddit_sportsanalytics_en`, `indiehackers_en`, `sportsbookreview_en`,
`covers_en`, and `hackernews_en`. Each has its own opening, emphasis, level of
statistical detail, and closing. The language can be overridden on a thread,
even if its style name has a language suffix. Category-specific facts cover
prediction and experiment milestones, Telegram customer milestones, releases,
and model versions. English copy for other categories uses the canonical event
title; Russian copy uses structured identifiers when available and otherwise
stays at category level rather than inserting an untranslated English title.
Missing metrics are omitted. Snapshot metrics are explicitly labelled as the
current collection snapshot, never as performance at an earlier threshold.

For example, the same prediction milestone can yield a UAbets update beginning
“Небольшое обновление по Magicscore...” and a quantitative r/algobetting update
beginning “Forward-testing update for my football probability model...”
Both separate a 1,000-prediction threshold from a 2,115-prediction collection
snapshot if those are the canonical facts.

Run:

```bash
python manage.py generate_magicscore_community_drafts --dry-run
python manage.py generate_magicscore_community_drafts
python manage.py generate_magicscore_community_drafts --event-key prediction_settled_1000 --platform uabets
python manage.py generate_magicscore_community_drafts --thread 12 --force
```

Only PUBLIC entries and ACTIVE threads on active platforms are eligible. Every
active thread is an explicit distribution target; seeding platforms alone does
not create drafts. Normal runs keep existing drafts, including DRAFT and SKIPPED.
`--force` can regenerate DRAFT or SKIPPED but never REVIEWED or PUBLISHED.
`--dry-run` previews counts without writes. Draft metadata records the template
version, event key, resolved language and style, and snapshot provenance. When
both the platform policy is `ALLOWED` and the thread explicitly allows links,
metadata may carry an acquisition code and a future link placeholder. The body
never inserts a promotional URL automatically; `RESTRICTED` and `REVIEW`
platforms receive no acquisition link context.
