class SofaScoreError(Exception):
    """Base Sofascore exception."""


class SofaScoreNotFound(SofaScoreError):
    """Requested resource was not found."""


class SofaScoreForbidden(SofaScoreError):
    """Sofascore rejected the request."""


class SofaScoreRequestError(SofaScoreError):
    """Network or server error."""