from app.errors.base import ApplicationError


class NotFoundError(ApplicationError):
    """404. Also used for another organization's record, so existence never leaks."""

    def __init__(self, message: str = "Resource not found"):
        super().__init__(message, status_code=404, code="NOT_FOUND")


class ResourceConflictError(ApplicationError):
    def __init__(self, message: str):
        super().__init__(message, status_code=409, code="RESOURCE_CONFLICT")


class BusinessRuleViolationError(ApplicationError):
    def __init__(self, message: str, details=None, metadata=None):
        super().__init__(
            message,
            status_code=422,
            code="BUSINESS_RULE_VIOLATION",
            details=details,
            metadata=metadata,
        )
