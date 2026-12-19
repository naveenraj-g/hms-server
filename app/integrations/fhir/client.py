"""A small client for fhir-server, called with the caller's own token.

fhir-server applies its own permissions and organization to that token, so nothing
here can reach more than the doctor could. Only this package talks HTTP to it.
"""

import time
from typing import Any

import httpx

from app.auth.models import AuthUser
from app.core.config import FhirConfig, settings
from app.core.logging import get_logger
from app.errors.auth import PermissionDeniedError
from app.errors.domain import BusinessRuleViolationError, NotFoundError
from app.errors.infrastructure import FhirServerError

logger = get_logger(__name__)

# Resource type -> its collection path under the FHIR server's base URL.
PATHS = {
    "Condition": "/conditions/",
    "Observation": "/observations/",
    "MedicationRequest": "/medication-requests/",
    "ServiceRequest": "/service-requests/",
    "Encounter": "/encounters/",
    "Appointment": "/appointments/",
    "Composition": "/compositions/",
    "Practitioner": "/practitioners/",
}

_FHIR_JSON = "application/fhir+json"


def _issues(response: httpx.Response) -> list[dict[str, str]]:
    """The reasons in a FHIR OperationOutcome, shortened. Never the whole body."""
    try:
        body = response.json()
    except ValueError:
        return []
    found: list[dict[str, str]] = []
    for issue in (body.get("issue") if isinstance(body, dict) else None) or []:
        text = issue.get("diagnostics") or (issue.get("details") or {}).get("text")
        if text:
            found.append({"message": str(text)[:300]})
    # fhir-server's own validation errors are `{"detail": ...}`.
    if not found and isinstance(body, dict) and body.get("detail"):
        found.append({"message": str(body["detail"])[:300]})
    return found[:10]


class FhirClient:
    def __init__(self, config: FhirConfig):
        self._http = httpx.AsyncClient(
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            follow_redirects=True,
        )

    async def create(self, actor: AuthUser, resource: dict[str, Any]) -> dict[str, Any]:
        return await self._send(
            actor, "POST", PATHS[resource["resourceType"]], json=resource
        )

    async def patch(
        self, actor: AuthUser, resource_type: str, resource_id: str, body: dict
    ) -> dict[str, Any]:
        return await self._send(
            actor, "PATCH", f"{PATHS[resource_type]}{resource_id}", json=body
        )

    async def read(
        self, actor: AuthUser, resource_type: str, resource_id: str
    ) -> dict[str, Any]:
        return await self._send(actor, "GET", f"{PATHS[resource_type]}{resource_id}")

    async def search(
        self, actor: AuthUser, resource_type: str, params: dict[str, str]
    ) -> list[dict[str, Any]]:
        bundle = await self._send(
            actor, "GET", PATHS[resource_type], params={**params, "_count": "20"}
        )
        return [e["resource"] for e in bundle.get("entry", []) if "resource" in e]

    async def search_mine(
        self, actor: AuthUser, resource_type: str
    ) -> list[dict[str, Any]]:
        """Records linked to the caller's user (`GET /<resource>/me`)."""
        bundle = await self._send(actor, "GET", f"{PATHS[resource_type]}me")
        return [e["resource"] for e in bundle.get("entry", []) if "resource" in e]

    @staticmethod
    def _log(method: str, path: str, status: int | None, started: float) -> None:
        """One line per call, so a slow one is easy to find (the FHIR server validates
        every write, and its validator can take seconds). Ids only, never the record."""
        logger.info(
            "FHIR call",
            extra={
                "event": "fhir.call",
                "method": method,
                "path": path,
                "status": status,
                "duration_ms": round((time.perf_counter() - started) * 1000),
            },
        )

    async def _send(
        self, actor: AuthUser, method: str, path: str, **kwargs: Any
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {actor.token}", "Accept": _FHIR_JSON}
        started = time.perf_counter()
        try:
            response = await self._http.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            self._log(method, path, None, started)
            raise FhirServerError(
                cause=exc,
                detail=f"{method} {path.split('?')[0]}: {type(exc).__name__}",
            ) from exc
        self._log(method, path, response.status_code, started)

        if response.is_success:
            try:
                return response.json()
            except ValueError as exc:
                raise FhirServerError(cause=exc) from exc

        issues = _issues(response)
        logger.warning(
            "FHIR server refused a request",
            extra={
                "event": "fhir.refused",
                "method": method,
                "path": path.split("?")[0],
                "status": response.status_code,
            },
        )
        status = response.status_code
        if status == 404:
            raise NotFoundError("A record the note points to was not found")
        if status == 403:
            raise PermissionDeniedError(
                "You are not allowed to write this to the patient record"
            )
        if status in (400, 409, 422):
            raise BusinessRuleViolationError(
                "The record was refused by the FHIR server", details=issues or None
            )
        raise FhirServerError(detail=f"{method} {path.split('?')[0]}: HTTP {status}")


def create_fhir_client() -> FhirClient:
    return FhirClient(settings.fhir)
