from app.errors.base import ApplicationError


class AuthenticationError(ApplicationError):
    """401. Deliberately never says which check failed."""

    def __init__(self, message: str = "Authentication required"):
        super().__init__(message, status_code=401, code="AUTHENTICATION_ERROR")


class PermissionDeniedError(ApplicationError):
    """403: the caller is known but not allowed."""

    def __init__(self, message: str):
        super().__init__(message, status_code=403, code="PERMISSION_DENIED")
