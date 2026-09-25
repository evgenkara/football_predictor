"""Pure immutable values passed into low-level rendering."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class RenderCrestAsset:
    path: Path
    sha256: str


@dataclass(frozen=True, slots=True)
class RenderAssetBundle:
    home_crest: RenderCrestAsset
    away_crest: RenderCrestAsset
    team_crests: tuple[tuple[int, RenderCrestAsset], ...] = ()
