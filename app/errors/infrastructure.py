from app.errors.base import ApplicationError


class InfrastructureError(ApplicationError):
    def __init__(self, message: str, cause: Exception | None = None):
        super().__init__(
            message,
            code="INFRASTRUCTURE_ERROR",
            cause=cause,
            is_operational=False,
        )


class DatabaseError(ApplicationError):
    def __init__(
        self,
        message: str = "Database operation failed",
        cause: Exception | None = None,
    ):
        super().__init__(
            message, code="DATABASE_ERROR", cause=cause, is_operational=False
        )


class FileStorageError(ApplicationError):
    """502. FileNest failed or refused us; the reason is only logged."""

    def __init__(self, cause: Exception | None = None):
        super().__init__(
            "File storage request failed",
            status_code=502,
            code="FILE_STORAGE_ERROR",
            metadata={"cause": repr(cause)} if cause else None,
            cause=cause,
            is_operational=False,
        )


class FhirServerError(ApplicationError):
    """502. The FHIR server could not be reached or failed; the reason is only logged."""

    def __init__(self, cause: Exception | None = None, detail: str | None = None):
        super().__init__(
            "The FHIR server request failed",
            status_code=502,
            code="FHIR_SERVER_ERROR",
            # Which call failed, never the record: it helps support find the cause.
            details=[{"message": detail}] if detail else None,
            metadata={"cause": repr(cause), "detail": detail},
            cause=cause,
            is_operational=False,
        )


class AgentServiceError(ApplicationError):
    """502. The AI agents service failed or refused; the reason is only logged."""

    def __init__(self, cause: Exception | None = None, detail: str | None = None):
        super().__init__(
            "The AI service could not produce suggestions",
            status_code=502,
            code="AGENT_SERVICE_ERROR",
            metadata={"cause": repr(cause), "detail": detail},
            cause=cause,
            is_operational=False,
        )
