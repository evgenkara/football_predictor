import math


def poisson_probability(
    goals,
    expected,
):
    return (
        math.exp(-expected)
        * expected ** goals
        / math.factorial(goals)
    )


def adjust_1x2(
    lambda_home,
    lambda_away,
    p_home,
    p_draw,
    p_away,
    rho,
):
    """
    Dixon-Coles correction for low scores:

    0-0
    0-1
    1-0
    1-1

    Input probabilities must come from the
    independent Poisson model.
    """

    p00 = (
        poisson_probability(
            0,
            lambda_home,
        )
        * poisson_probability(
            0,
            lambda_away,
        )
    )

    p01 = (
        poisson_probability(
            0,
            lambda_home,
        )
        * poisson_probability(
            1,
            lambda_away,
        )
    )

    p10 = (
        poisson_probability(
            1,
            lambda_home,
        )
        * poisson_probability(
            0,
            lambda_away,
        )
    )

    p11 = (
        poisson_probability(
            1,
            lambda_home,
        )
        * poisson_probability(
            1,
            lambda_away,
        )
    )

    # Original probabilities are replaced
    # by Dixon-Coles corrected probabilities.

    new_p00 = p00 * (
        1
        - lambda_home
        * lambda_away
        * rho
    )

    new_p01 = p01 * (
        1
        + lambda_home
        * rho
    )

    new_p10 = p10 * (
        1
        + lambda_away
        * rho
    )

    new_p11 = p11 * (
        1 - rho
    )

    home = (
        p_home
        - p10
        + new_p10
    )

    draw = (
        p_draw
        - p00
        - p11
        + new_p00
        + new_p11
    )

    away = (
        p_away
        - p01
        + new_p01
    )

    # Safety normalization.
    total = (
        home
        + draw
        + away
    )

    return {
        "p_home": home / total,
        "p_draw": draw / total,
        "p_away": away / total,
    }
