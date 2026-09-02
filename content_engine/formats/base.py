"""Small immutable definition used by render and narration dispatch."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True, slots=True)
class ContentFormatDefinition:
    content_type: str
    display_name: str
    lifecycle: str
    payload_validator: Callable
    scene_plan_builder: Callable
    narration_plan_builder: Callable
    requires_team_crests: bool = True

    def __post_init__(self):
        if not isinstance(self.content_type, str) or not self.content_type.strip():
            raise ValueError("Content format type must be non-empty text.")
        if self.lifecycle not in {"pre_match", "post_match"}:
            raise ValueError("Content format lifecycle must be pre_match or post_match.")
        for value in (
            self.payload_validator,
            self.scene_plan_builder,
            self.narration_plan_builder,
        ):
            if not callable(value):
                raise TypeError("Content format handlers must be callable.")
