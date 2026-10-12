"""Explicit FC-006B production-candidate and human-audition profiles."""

from content_engine.audio.models import NeuralVoiceConfig


CHATTERBOX_NEUTRAL_ANALYST = NeuralVoiceConfig(
    voice_profile="neutral-analyst",
    exaggeration=0.50,
    cfg_weight=0.45,
    temperature=0.80,
)

CHATTERBOX_ENERGETIC_ANALYST = NeuralVoiceConfig(
    voice_profile="energetic-analyst",
    exaggeration=0.58,
    cfg_weight=0.40,
    temperature=0.80,
)

CHATTERBOX_RESTRAINED_ANALYST = NeuralVoiceConfig(
    voice_profile="restrained-analyst",
    exaggeration=0.45,
    cfg_weight=0.50,
    temperature=0.75,
)

PRODUCTION_CANDIDATE_VOICE_CONFIG = CHATTERBOX_NEUTRAL_ANALYST

CHATTERBOX_AUDITION_PROFILES = (
    ("a", CHATTERBOX_NEUTRAL_ANALYST),
    ("b", CHATTERBOX_ENERGETIC_ANALYST),
    ("c", CHATTERBOX_RESTRAINED_ANALYST),
)

AUDITION_TEXT = (
    "North City against South United in Demo League, kickoff 6 PM UTC. "
    "Both teams to score: yes, 68 percent. "
    "Over 2.5 goals: 61 percent. "
    "See the full match analysis in Magicscore."
)
