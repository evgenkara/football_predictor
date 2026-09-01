# Magicscore Content Assets

## Canonical team crest layer

FC-005B introduces one current `content_engine.TeamCrestAsset` for one canonical
`football.Team`. The protected one-to-one relationship uses only canonical
`Team.id`; provider team IDs are not asset identity.

```text
football.Team
    ↓ PROTECT
TeamCrestAsset
    ↓ approved local resolution
RenderAssetBundle
    ↓
pure Pillow frame composition
```

The row stores metadata, never image bytes: relative logical path, SHA-256, PNG MIME
type, normalized dimensions, status, source name/reference, approval flag, and
timestamps. The operational root defaults to `artifacts/content/assets/`; files use
`team-crests/<canonical-team-id>/<normalized-sha256>.png`. The directory is
Git-ignored, and isolated tests/jobs may inject another root.

## Local-only ingestion and normalization

`register_team_crest(...)` accepts an existing local filesystem path. HTTP, HTTPS,
FTP, data URLs, downloads, provider sync, SVG, and arbitrary remote references are
rejected. PNG, JPEG, and WebP inputs are decoded with Pillow, bounded by dimension
and pixel limits, converted to RGBA, downsampled with LANCZOS when needed, and
centered without distortion on a transparent 512×512 PNG canvas. Tiny artwork is
not aggressively upscaled. SHA-256 is computed from the exact normalized PNG bytes
and becomes the filename.

Identical normalized input is idempotent and does not rewrite provenance. A
different image requires explicit `replace=True` or the command's `--replace` flag.
Replacement updates the one current row; completed `ContentRender` records remain
historical evidence. Earlier files are retained as operational data rather than
automatically deleted.

```text
python manage.py import_team_crest --team-id 123 --file /licensed/crest.png \
  --source-name licensed-source --source-reference contract-2026 --usage-approved
```

## Provenance and rights

`source_name` and `source_reference` retain supplied provenance.
`usage_approved=False` is the safe default. FC-005B does not determine copyright,
trademark, or licensing rights automatically. Production ingestion must use an
authorized/licensed source and approval must be explicit. Locally generated
synthetic test/demo crests may be approved for their narrow purpose.

## Resolution and missing-crest policy

Only `READY` plus `usage_approved=True` assets resolve. Resolution confirms that
each path stays beneath the configured root, the file exists, SHA-256 matches,
Pillow decodes it as PNG, and dimensions match metadata. Low-level rendering gets
only immutable `RenderAssetBundle`; it never queries Django, football, providers,
or the network.

Match Preview and Prediction of the Day require both crests. Missing, unapproved,
non-ready, unsafe, corrupt, or tampered assets raise `MissingTeamCrest`. The
high-level renderer records a FAILED `ContentRender` and restores the item to READY
for retry. There is no production fake-badge fallback.

Current `content.v1` predates team-ID fields. Resolution uses optional canonical IDs
when supplied and otherwise reads only `home_team_id` and `away_team_id` from the
item's protected canonical `primary_match`; it does not rediscover display data. A
future authorized/licensed provider importer may populate this layer, separately
from rendering.
