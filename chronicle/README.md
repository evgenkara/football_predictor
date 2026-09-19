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
