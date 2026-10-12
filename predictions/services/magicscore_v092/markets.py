"""Frozen lambda-to-1X2 conversions."""

import math

import numpy as np
from scipy.stats import skellam

from .constants import POISSON_MAX_GOALS, PROBABILITY_FLOOR


def _normalized(home, draw, away, *, clip=False):
    probabilities = np.asarray([home, draw, away], dtype=float)
    if clip:
        probabilities = np.clip(probabilities, PROBABILITY_FLOOR, 1.0)
    probabilities /= probabilities.sum()
    return {
        "p_home": float(probabilities[0]),
        "p_draw": float(probabilities[1]),
        "p_away": float(probabilities[2]),
    }


def skellam_1x2(lambda_home, lambda_away):
    p_draw = skellam.pmf(0, lambda_home, lambda_away)
    p_away = skellam.cdf(-1, lambda_home, lambda_away)
    p_home = 1.0 - p_draw - p_away
    return _normalized(p_home, p_draw, p_away, clip=True)


def poisson_vector(expected, max_goals=POISSON_MAX_GOALS):
    probabilities = np.empty(max_goals + 1, dtype=float)
    probabilities[0] = math.exp(-expected)
    for goals in range(1, max_goals + 1):
        probabilities[goals] = probabilities[goals - 1] * expected / goals
    return probabilities


def poisson_1x2(lambda_home, lambda_away, max_goals=POISSON_MAX_GOALS):
    matrix = np.outer(
        poisson_vector(lambda_home, max_goals),
        poisson_vector(lambda_away, max_goals),
    )
    matrix /= matrix.sum()
    return _normalized(
        np.tril(matrix, -1).sum(),
        np.trace(matrix),
        np.triu(matrix, 1).sum(),
    )
