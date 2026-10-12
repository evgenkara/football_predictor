"""Immutable constants for the frozen Magicscore 1X2 v0.9.2 model."""

MODEL_VERSION = "magicscore_1x2_v0.9.2"
FORM_HALF_LIFE_DAYS = 60.0
ELO_HALF_LIFE_DAYS = 180.0
AD_HALF_LIFE_DAYS = 180.0
PROVIDER = "api_football"

HISTORY_START = "2022-01-01T00:00:00+00:00"
TRAINING_START_YEAR = 2023
ROLLING_WINDOW = 5

ELO_BASE_RATING = 1500.0
ELO_K_FACTOR = 20.0
ELO_HOME_ADVANTAGE = 60.0

ATTACK_DEFENSE_LEARNING_RATE = 0.035
ATTACK_DEFENSE_RATING_SHRINK = 0.995
ATTACK_DEFENSE_RATING_LIMIT = 1.50
STARTUP_HOME_GOALS = 1.50
STARTUP_AWAY_GOALS = 1.20
MIN_TOURNAMENT_MATCHES = 100
MIN_GLOBAL_MATCHES = 1000
HOME_BASELINE_MIN = 0.60
HOME_BASELINE_MAX = 3.00
AWAY_BASELINE_MIN = 0.50
AWAY_BASELINE_MAX = 2.80
LAMBDA_MIN = 0.05
LAMBDA_MAX = 6.00

ATTACK_DEFENSE_WEIGHT = 0.5700
SOS_POISSON_WEIGHT = 0.2838
DIRECT_1X2_WEIGHT = 0.1462
HIGH_CONFIDENCE_THRESHOLD = 0.745

POISSON_MAX_GOALS = 12
PROBABILITY_FLOOR = 1e-9

RAW_METRICS = (
    "shots",
    "shots_on_goal",
    "shots_inside_box",
    "shots_outside_box",
    "blocked_shots",
    "possession",
    "corners",
    "passes",
    "passes_accurate",
)

RAW_STATISTICS_FIELDS = {
    metric: (f"home_{metric}", f"away_{metric}")
    for metric in RAW_METRICS
}

HGB_COMMON_PARAMETERS = {
    "learning_rate": 0.05,
    "max_iter": 350,
    "max_leaf_nodes": 31,
    "min_samples_leaf": 40,
    "l2_regularization": 1.0,
    "random_state": 42,
}


def frozen_constants(*, form_half_life=FORM_HALF_LIFE_DAYS,
                     elo_half_life=ELO_HALF_LIFE_DAYS,
                     ad_half_life=AD_HALF_LIFE_DAYS):
    """Return a JSON-serializable record of every frozen model parameter."""
    return {
        "model_version": MODEL_VERSION,
        "provider": PROVIDER,
        "history_start": HISTORY_START,
        "training_start_year": TRAINING_START_YEAR,
        "rolling_window": ROLLING_WINDOW,
        "form_half_life_days": float(form_half_life),
        "elo_half_life_days": float(elo_half_life),
        "ad_half_life_days": float(ad_half_life),
        "raw_metrics": list(RAW_METRICS),
        "elo": {
            "base_rating": ELO_BASE_RATING,
            "k_factor": ELO_K_FACTOR,
            "home_advantage": ELO_HOME_ADVANTAGE,
        },
        "attack_defense": {
            "learning_rate": ATTACK_DEFENSE_LEARNING_RATE,
            "rating_shrink": ATTACK_DEFENSE_RATING_SHRINK,
            "rating_limit": ATTACK_DEFENSE_RATING_LIMIT,
            "startup_home_goal_baseline": STARTUP_HOME_GOALS,
            "startup_away_goal_baseline": STARTUP_AWAY_GOALS,
            "min_tournament_matches": MIN_TOURNAMENT_MATCHES,
            "min_global_matches": MIN_GLOBAL_MATCHES,
            "home_baseline_clamp": [HOME_BASELINE_MIN, HOME_BASELINE_MAX],
            "away_baseline_clamp": [AWAY_BASELINE_MIN, AWAY_BASELINE_MAX],
            "lambda_clamp": [LAMBDA_MIN, LAMBDA_MAX],
        },
        "sos_poisson": {
            "loss": "poisson",
            **HGB_COMMON_PARAMETERS,
            "max_goals": POISSON_MAX_GOALS,
        },
        "direct_1x2": {
            "loss": "log_loss",
            **HGB_COMMON_PARAMETERS,
            "class_order": [0, 1, 2],
        },
        "ensemble": {
            "attack_defense": ATTACK_DEFENSE_WEIGHT,
            "sos_poisson": SOS_POISSON_WEIGHT,
            "direct_1x2": DIRECT_1X2_WEIGHT,
        },
        "high_confidence_threshold": HIGH_CONFIDENCE_THRESHOLD,
    }
