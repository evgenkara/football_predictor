"""Chronological Elo with inactivity shrink toward the 1500 prior."""

import math

from .constants import ELO_BASE_RATING, ELO_HALF_LIFE_DAYS, ELO_HOME_ADVANTAGE, ELO_K_FACTOR


def age_days(last_seen, as_of):
    if last_seen is None:
        return math.nan
    seconds = (as_of - last_seen).total_seconds()
    if seconds < 0:
        raise ValueError("Future history cannot be used at as_of")
    return seconds / 86400.0


def decay(age, half_life):
    if half_life <= 0:
        raise ValueError("half_life must be positive")
    return math.exp(-math.log(2.0) * age / half_life)


class EloTracker:
    def __init__(self, half_life=ELO_HALF_LIFE_DAYS, *, decay_enabled=True):
        self.half_life = half_life
        self.decay_enabled = decay_enabled
        self.ratings = {}
        self.matches_played = {}
        self.last_seen = {}

    def match_count(self, team_id):
        return self.matches_played.get(team_id, 0)

    def inactivity_days(self, team_id, as_of):
        return age_days(self.last_seen.get(team_id), as_of)

    def rating(self, team_id, as_of):
        if team_id not in self.last_seen:
            return ELO_BASE_RATING
        if not self.decay_enabled:
            # Still validate chronology; inactivity remains observable in A.
            self.inactivity_days(team_id, as_of)
            return self.ratings[team_id]
        return ELO_BASE_RATING + (self.ratings[team_id] - ELO_BASE_RATING) * decay(
            self.inactivity_days(team_id, as_of), self.half_life
        )

    def expected_home(self, home_id, away_id, as_of):
        home = self.rating(home_id, as_of) + ELO_HOME_ADVANTAGE
        away = self.rating(away_id, as_of)
        return 1.0 / (1.0 + 10.0 ** ((away - home) / 400.0))

    def update(self, match):
        as_of = match.start_timestamp
        home_id, away_id = match.home_team_id, match.away_team_id
        home = self.rating(home_id, as_of)
        away = self.rating(away_id, as_of)
        expected = self.expected_home(home_id, away_id, as_of)
        actual = 1.0 if match.home_score > match.away_score else (
            0.5 if match.home_score == match.away_score else 0.0
        )
        change = ELO_K_FACTOR * (actual - expected)
        self.ratings[home_id] = home + change
        self.ratings[away_id] = away - change
        for team_id in (home_id, away_id):
            self.matches_played[team_id] = self.match_count(team_id) + 1
            self.last_seen[team_id] = as_of
