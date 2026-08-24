class SofaScoreError(Exception):
    """Base Sofascore exception."""


class SofaScoreNotFound(SofaScoreError):
    """Requested resource was not found."""


class SofaScoreForbidden(SofaScoreError):
    """Sofascore rejected the request."""


class SofaScoreChallenge(SofaScoreForbidden):
    """Sofascore anti-bot challenge is active."""


class SofaScoreRequestError(SofaScoreError):
    """Network or server error."""