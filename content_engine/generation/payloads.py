"""Serialization of immutable generated content into the content.v1 schema."""


def _signal_payload(signal):
    payload = {
        "market": signal.market,
        "label": signal.label,
        "probability": signal.probability,
        "separation": signal.separation,
    }
    if signal.team is not None:
        payload["team"] = signal.team
    return payload


def generated_content_payload(content):
    payload = {
        "version": content.payload_version,
        "content_type": content.content_type,
        "generator": {
            "name": content.generator_name,
            "version": content.generator_version,
        },
        "match": {
            "id": content.match_id,
            "home_team": content.home_team,
            "away_team": content.away_team,
            "tournament": content.tournament,
            "country_code": content.country_code,
            "kickoff_at": content.kickoff_at,
        },
        "narrative": {
            "hook": content.hook,
            "sections": [
                {
                    "kind": section.kind.value,
                    "text": section.text,
                    "facts": [
                        {"name": fact.name, "value": fact.value}
                        for fact in section.facts
                    ],
                }
                for section in content.sections
            ],
        },
        "cta": {"text": content.cta.text},
    }
    if content.prediction_snapshot_id is not None:
        payload["prediction"] = {
            "snapshot_id": content.prediction_snapshot_id,
            "signals": [_signal_payload(signal) for signal in content.signals],
        }
    if content.format_payload:
        payload.update(content.format_payload)
    return payload
