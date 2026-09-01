"""Pure deterministic construction of the FC-004 scene timeline."""

from content_engine.rendering.models import RenderContent, Scene, SceneType, Timeline


INTRO_MS = 3000
MATCH_MS = 4000
PRIMARY_MS = 4000
SUPPORT_MS = 3000
CONTEXT_MS = 5000
CTA_MS = 4000


def build_timeline(content):
    if not isinstance(content, RenderContent):
        raise TypeError("RenderContent is required.")

    specs = [
        (SceneType.BRAND_INTRO, "brand-intro", "MAGICSCORE", content.hook, "", None, INTRO_MS),
        (
            SceneType.MATCH_TITLE,
            "match-title",
            content.match.tournament.upper(),
            f"{content.match.home_team}\nvs\n{content.match.away_team}",
            content.match.kickoff_at,
            None,
            MATCH_MS,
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
                PRIMARY_MS,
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
                    SUPPORT_MS,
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
                CONTEXT_MS,
            )
        )
    specs.append((SceneType.CTA, "cta", "MAGICSCORE", content.cta, "", None, CTA_MS))

    scenes = []
    start_ms = 0
    for scene_type, key, eyebrow, headline, body, probability, duration_ms in specs:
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
            )
        )
        start_ms += duration_ms
    return Timeline(tuple(scenes))
