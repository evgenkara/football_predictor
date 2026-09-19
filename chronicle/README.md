# Magicscore chronicle and community drafts

`ChronicleEntry` stores each project event once. Its `facts` and `metrics` are
canonical, language-independent data. The title and description describe the
event for internal inspection; rendered forum copy belongs in `CommunityDraft`.

`CommunityPlatform` supplies default language and style. A `CommunityThread`
can override either one, so threads on the same platform can serve different
audiences. `build_community_context(entry, thread)` returns the canonical event
and the target thread's effective language, style, platform, acquisition code,
facts, and metrics. Future generation should compose native content for that
audience from this context rather than translate another community's draft.

`CommunityDraft` stores one publication record per event and thread. Language
and style are stored on the draft to record what was used. The database rejects
a second draft for the same event and thread. Publication status and external
URL are recorded manually in this foundation layer; no posting or generation
service is included.

Run `python manage.py seed_magicscore_community` after applying migrations to
create the seven initial platforms. The command does not create threads or
overwrite existing platform records. Set thread URLs and platform link policies
after checking each community's current rules.

## Automatic milestones

`python manage.py collect_magicscore_chronicle --dry-run` previews event keys
without writing. Run without `--dry-run` to create reached milestones. Repeated
runs keep the original entry through the unique `event_key` constraint. The
command reports errors per collector and exits with an error if any source fails.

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
