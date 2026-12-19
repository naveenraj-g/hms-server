from typing import Any


class ApplicationError(Exception):
    """Base of every error this application raises on purpose.

    `code` is sent to the client and is stable; `metadata` is only logged.
    """

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 500,
        code: str = "APPLICATION_ERROR",
        details: list[dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
        cause: Exception | None = None,
        is_operational: bool = True,
    ):
        super().__init__(message)
        self.name = type(self).__name__
        self.message = message
        self.status_code = status_code
        self.code = code
        self.details = details
        self.metadata = metadata
        self.cause = cause
        self.is_operational = is_operational
