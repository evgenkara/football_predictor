"""Pure deterministic construction of the FC-005C readable scene timeline."""

from content_engine.rendering.models import RenderContent, Scene, SceneType, Timeline


# All scene durations are semantic, integer-frame-aligned tokens at 30 fps.
# The standard two-supporting-signal profile is exactly 20.4 seconds.
BRAND_IMPACT_MS = 1500
MATCH_IDENTITY_MS = 3800
PRIMARY_FOCUS_MS = 5000
SUPPORTING_FOCUS_MS = 3800
MATCH_CONTEXT_MS = 3600
CTA_CLOSE_MS = 2500


def build_timeline(content):
    if not isinstance(content, RenderContent):
        raise TypeError("RenderContent is required.")

    specs = [
        (SceneType.BRAND_INTRO, "brand-intro", "MAGICSCORE", content.hook, "", None, BRAND_IMPACT_MS, "both"),
        (
            SceneType.MATCH_TITLE,
            "match-title",
            content.match.tournament.upper(),
            f"{content.match.home_team}\nvs\n{content.match.away_team}",
            content.match.kickoff_display or content.match.kickoff_at,
            None,
            MATCH_IDENTITY_MS,
            "both",
        ),
    ]
    if content.signals:
        primary = content.signals[0]
        specs.append(
            (
                SceneType.PRIMARY_SIGNAL,
                "primary-signal",
                "PRIMARY SIGNAL",
                primary.label,
                "MODEL PROBABILITY",
                primary.probability,
                PRIMARY_FOCUS_MS,
                _crest_role(primary.team, content),
            )
        )
        for index, signal in enumerate(content.signals[1:3], start=1):
            specs.append(
                (
                    SceneType.SUPPORTING_SIGNAL,
                    f"supporting-signal-{index}",
                    f"SUPPORTING SIGNAL {index}",
                    signal.label,
                    "MODEL PROBABILITY",
                    signal.probability,
                    SUPPORTING_FOCUS_MS,
                    _crest_role(signal.team, content),
                )
            )
    else:
        specs.append(
            (
                SceneType.MATCH_CONTEXT,
                "match-context",
                "MATCH CONTEXT",
                content.context,
                content.match.tournament,
                None,
                MATCH_CONTEXT_MS,
                "both",
            )
        )
    specs.append((SceneType.CTA, "cta", "MAGICSCORE", content.cta, "", None, CTA_CLOSE_MS, "both"))

    scenes = []
    start_ms = 0
    for scene_type, key, eyebrow, headline, body, probability, duration_ms, crest_role in specs:
        scenes.append(
            Scene(
                key=key,
                start_ms=start_ms,
                duration_ms=duration_ms,
                scene_type=scene_type,
                eyebrow=eyebrow,
                headline=headline,
                body=body,
                probability=probability,
                crest_role=crest_role,
            )
        )
        start_ms += duration_ms
    return Timeline(tuple(scenes))


def _crest_role(team, content):
    """Use only structured signal metadata; never infer association from label text."""

    if team == content.match.home_team:
        return "home"
    if team == content.match.away_team:
        return "away"
    return "both"
