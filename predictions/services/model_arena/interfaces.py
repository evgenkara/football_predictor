"""Small immutable data contracts shared by Arena models."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ArenaTarget:
    match_id: int
    kickoff: datetime
    home_team_id: int
    away_team_id: int
    tournament_id: int
    season_id: int
    home_score: int
    away_score: int

    @property
    def outcome(self):
        if self.home_score > self.away_score:
            return 0
        if self.home_score == self.away_score:
            return 1
        return 2


@dataclass(frozen=True)
class ArenaPrediction:
    match_id: int
    model_name: str
    p_home: float
    p_draw: float
    p_away: float

    @property
    def probabilities(self):
        return (
            self.p_home,
            self.p_draw,
            self.p_away,
        )

    @property
    def predicted_outcome(self):
        return max(
            range(3),
            key=self.probabilities.__getitem__,
        )

    @property
    def confidence(self):
        return max(self.probabilities)
