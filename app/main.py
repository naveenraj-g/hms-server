from contextlib import asynccontextmanager
from typing import Any, cast

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError, ResponseValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse, Response
from scalar_fastapi import get_scalar_api_reference
from sqlalchemy import text
from starlette.exceptions import HTTPException

from app.auth.dependencies import get_current_user
from app.core.config import settings
from app.core.database import Database
from app.core.logging import get_logger, setup_logging
from app.core.openapi_tags import OPENAPI_TAGS
from app.core.redis import redis_client
from app.core.schema_utils import COMPONENT_SCHEMAS
from app.di.container import container
from app.errors.base import ApplicationError
from app.errors.handlers import (
    application_error_handler,
    http_exception_handler,
    request_validation_exception_handler,
    response_validation_exception_handler,
    unhandled_exception_handler,
)
from app.middleware import (
    AccessLogMiddleware,
    RateLimitMiddleware,
    request_context_middleware,
)
from app.routers import discover_routers

setup_logging()
logger = get_logger(__name__)

db: Database = container.core.database()

API_PREFIX = "/api/v1"


async def log_route_entry(request: Request) -> None:
    """DEBUG-level entry line for every mounted route."""
    if not logger.isEnabledFor(10):  # logging.DEBUG
        return
    route = request.scope.get("route")
    logger.debug(
        "Route entered",
        extra={
            "event": "route.entered",
            "operation_id": getattr(route, "operation_id", None)
            or getattr(route, "name", None),
            "path_params": dict(request.path_params),
            "query_params": dict(request.query_params),
        },
    )


def mount_routers(app: FastAPI) -> None:
    """Mount the routers listed in routes.enabled under /api/v1, all behind JWT
    authentication. Routes add require_permission(...) for access control.

    Called from lifespan(). Kept separate so tests can call it, since httpx's
    ASGITransport does not run the lifespan protocol.
    """
    routers = discover_routers()
    enabled = set(settings.routes.enabled)
    if "all" in enabled:
        enabled = set(routers)
    if unknown := enabled - set(routers):
        logger.warning(
            "routes.enabled names routers that do not exist",
            extra={"event": "startup.unknown_routes", "routes": sorted(unknown)},
        )

    api_router = APIRouter()
    active_tags = {"Health"}
    mounted = []
    for name, router in routers.items():
        if name in enabled:
            api_router.include_router(router)
            active_tags.update(router.tags)
            mounted.append(name)

    if "files" in mounted and not (
        settings.FILENEST_API_KEY and settings.FILENEST_PROJECT_ID
    ):
        raise RuntimeError(
            "The files router needs FILENEST_API_KEY and FILENEST_PROJECT_ID"
        )

    app.include_router(
        api_router,
        prefix=API_PREFIX,
        dependencies=[Depends(get_current_user), Depends(log_route_entry)],
    )
    app.openapi_tags = [tag for tag in OPENAPI_TAGS if tag["name"] in active_tags]
    logger.info(
        "Mounted routers",
        extra={
            "event": "startup.routes_mounted",
            "count": len(mounted),
            "routes": sorted(mounted),
        },
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        "Starting up the application",
        extra={
            "event": "startup.begin",
            "environment": settings.ENVIRONMENT,
            "log_level": settings.logging.level,
            "redis_enabled": settings.redis.enabled,
            "rate_limit_backend": settings.rate_limit.backend,
            "debug_payloads": settings.logging.debug_payloads,
        },
    )
    if settings.logging.debug_payloads:
        logger.warning(
            "debug_payloads is ENABLED: full request payloads are being logged. "
            "Local development only.",
            extra={"event": "startup.phi_logging_enabled"},
        )

    await db.create_extensions()
    mount_routers(app)

    app.state.redis = None
    if settings.redis.enabled and redis_client is not None:
        try:
            await cast(Any, redis_client.ping())
            app.state.redis = redis_client
            logger.info(
                "Connected to Redis", extra={"event": "startup.redis_connected"}
            )
        except Exception as exc:
            logger.error(
                "Failed to connect to Redis",
                extra={"event": "startup.redis_failed"},
                exc_info=exc,
            )

    yield

    logger.info("Shutting down", extra={"event": "shutdown.begin"})
    if settings.FILENEST_API_KEY:
        await container.files.filenest_client().aclose()
    await db.disconnect()


app = FastAPI(
    title=settings.app.title,
    version=settings.app.version,
    description="Hospital management system REST API.",
    docs_url="/docs" if settings.app.docs_enabled else None,
    redoc_url="/redoc" if settings.app.docs_enabled else None,
    lifespan=lifespan,
)
app.container = container

app.add_exception_handler(ApplicationError, application_error_handler)
app.add_exception_handler(RequestValidationError, request_validation_exception_handler)
app.add_exception_handler(
    ResponseValidationError, response_validation_exception_handler
)
# Starlette's class, so that unknown paths (404) and methods (405) are covered too.
app.add_exception_handler(HTTPException, http_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

# The last middleware added is the outermost:
#   cors -> request_context -> access_log -> rate_limit
app.add_middleware(
    RateLimitMiddleware,
    backend=settings.rate_limit.backend,
    read_limit=settings.rate_limit.read_limit,
    write_limit=settings.rate_limit.write_limit,
    window_seconds=settings.rate_limit.window_seconds,
)
app.add_middleware(AccessLogMiddleware)
app.middleware("http")(request_context_middleware)
if settings.cors.enabled:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors.allow_origins,
        allow_credentials=settings.cors.allow_credentials,
        allow_methods=settings.cors.allow_methods,
        allow_headers=settings.cors.allow_headers,
    )

if settings.app.docs_enabled:

    @app.get("/docs/scalar", include_in_schema=False)
    async def scalar_docs():
        return get_scalar_api_reference(openapi_url=app.openapi_url, title=app.title)


_AUTH_ERRORS = {
    "401": "Unauthorized - the bearer token is missing, invalid or expired.",
    "403": "Forbidden - missing permission, or no active organization.",
}


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )
    components = schema.setdefault("components", {})
    # Shared sub-schemas collected by app.core.schema_utils.inline_schema().
    for name, definition in COMPONENT_SCHEMAS.items():
        components.setdefault("schemas", {}).setdefault(name, definition)
    components["securitySchemes"] = {
        "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}
    }
    schema["security"] = [{"BearerAuth": []}]
    for path, path_item in schema.get("paths", {}).items():
        for operation in path_item.values():
            if path.startswith("/health"):
                operation["security"] = []
                continue
            for code, description in _AUTH_ERRORS.items():
                operation.setdefault("responses", {}).setdefault(
                    code, {"description": description}
                )
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi  # type: ignore[method-assign]


@app.get(
    "/health",
    operation_id="health_check",
    summary="Liveness probe",
    description="200 while the process is running. No authentication required.",
    tags=["Health"],
)
async def health_check(request: Request):
    return JSONResponse({"status": "ok", "req_id": request.state.request_id})


@app.get(
    "/health/ready",
    operation_id="readiness_check",
    summary="Readiness probe",
    description=(
        "200 only when the database and Redis are reachable. No authentication required."
    ),
    tags=["Health"],
    responses={503: {"description": "One or more dependencies are unavailable"}},
)
async def readiness_check(request: Request):
    checks: dict[str, str] = {}

    try:
        async with db.session() as session:
            await session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:
        logger.error("Readiness: database check failed", exc_info=exc)
        checks["database"] = "unavailable"

    if not settings.redis.enabled:
        checks["redis"] = "disabled"
    else:
        checks["redis"] = "unavailable"
        redis = getattr(request.app.state, "redis", None)
        if redis is not None:
            try:
                await redis.ping()
                checks["redis"] = "ok"
            except Exception as exc:
                logger.error("Readiness: Redis check failed", exc_info=exc)

    healthy = "unavailable" not in checks.values()
    return JSONResponse(
        {
            "status": "ok" if healthy else "degraded",
            "req_id": request.state.request_id,
            "checks": checks,
        },
        status_code=200 if healthy else 503,
    )


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)
