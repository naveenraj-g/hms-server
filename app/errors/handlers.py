from fastapi import Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from starlette.exceptions import HTTPException

from app.core.logging import get_logger
from app.errors.base import ApplicationError
from app.errors.response import error_response

logger = get_logger(__name__)

_INTERNAL = "Internal server error"


def _context(request: Request) -> dict:
    return {
        "method": request.method,
        "path": request.url.path,
        "client_ip": request.client.host if request.client else None,
    }


async def application_error_handler(request: Request, exc: ApplicationError):
    extra = {
        **_context(request),
        "error_name": exc.name,
        "error_code": exc.code,
        "status_code": exc.status_code,
        "metadata": exc.metadata,
    }
    if exc.is_operational:
        logger.warning(
            "Operational application error",
            extra={**extra, "event": "error.operational"},
        )
    else:
        logger.error(
            "Non-operational application error",
            extra={**extra, "event": "error.non_operational"},
            exc_info=exc,
        )
    server_error = exc.status_code >= 500
    return error_response(
        exc.status_code,
        exc.code,
        _INTERNAL if server_error else exc.message,
        None if server_error else exc.details,
    )


async def request_validation_exception_handler(
    request: Request, exc: RequestValidationError
):
    details = [
        {
            "field": ".".join(str(loc) for loc in err["loc"] if loc != "body"),
            "message": err["msg"],
        }
        for err in exc.errors()
    ]
    # Field names and messages only: the rejected input is patient data.
    logger.info(
        "Request schema validation failed",
        extra={**_context(request), "event": "error.validation", "errors": details},
    )
    return error_response(422, "VALIDATION_ERROR", "Request validation failed", details)


async def response_validation_exception_handler(
    request: Request, exc: ResponseValidationError
):
    logger.critical(
        "Response validation failed",
        extra={**_context(request), "event": "error.response_validation"},
        exc_info=exc,
    )
    return error_response(500, "INTERNAL_ERROR", _INTERNAL)


async def http_exception_handler(request: Request, exc: HTTPException):
    logger.warning(
        "HTTP exception raised",
        extra={
            **_context(request),
            "event": "error.http_exception",
            "status_code": exc.status_code,
            "detail": exc.detail,
        },
    )
    return error_response(
        exc.status_code, "HTTP_ERROR", str(exc.detail), headers=exc.headers
    )


async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.critical(
        "Unhandled exception occurred",
        extra={
            **_context(request),
            "event": "error.unhandled",
            "error_type": type(exc).__name__,
        },
        exc_info=exc,
    )
    return error_response(500, "INTERNAL_ERROR", _INTERNAL)
