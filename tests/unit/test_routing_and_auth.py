"""Router discovery, config-driven mounting and the auth rules, on a throwaway
router (the server has no domain routers yet)."""

import sys
import types

import pytest
from fastapi import APIRouter, Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from app import main, routers
from app.auth import dependencies
from app.auth.models import AuthUser
from app.auth.rbac import require_permission
from app.core.config import settings
from app.errors.base import ApplicationError
from app.errors.handlers import application_error_handler


@pytest.fixture
def sample_router(monkeypatch):
    router = APIRouter(prefix="/samples", tags=["Samples"])

    @router.get("", operation_id="list_samples")
    async def list_samples(
        actor: AuthUser = Depends(require_permission("sample", "read")),
    ):
        return {"sub": actor.sub, "org_id": actor.org_id}

    module = types.ModuleType("app.routers.sample")
    module.router = router
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(routers, "sample", module, raising=False)
    monkeypatch.setattr(routers, "__all__", ["sample"])


async def _get(monkeypatch, enabled, claims=None, token=True):
    monkeypatch.setattr(settings.routes, "enabled", enabled)
    monkeypatch.setattr(dependencies, "decode_token", lambda _: claims)
    api = FastAPI()
    api.add_exception_handler(ApplicationError, application_error_handler)
    main.mount_routers(api)
    headers = {"Authorization": "Bearer t"} if token else {}
    async with AsyncClient(
        transport=ASGITransport(app=api), base_url="http://t"
    ) as http:
        return await http.get("/api/v1/samples", headers=headers)


CLAIMS = {"sub": "u1", "activeOrganizationId": "o1", "permissions": ["sample:read"]}


@pytest.mark.parametrize("enabled", [["sample"], ["all"]])
async def test_enabled_router_is_mounted(sample_router, monkeypatch, enabled):
    response = await _get(monkeypatch, enabled, CLAIMS)
    assert response.json() == {"sub": "u1", "org_id": "o1"}


async def test_router_not_listed_is_not_mounted(sample_router, monkeypatch):
    assert (await _get(monkeypatch, [], CLAIMS)).status_code == 404


async def test_missing_token_is_401(sample_router, monkeypatch):
    response = await _get(monkeypatch, ["sample"], CLAIMS, token=False)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "claims",
    [
        {**CLAIMS, "permissions": []},
        {**CLAIMS, "activeOrganizationId": None},
    ],
)
async def test_missing_permission_or_organization_is_403(
    sample_router, monkeypatch, claims
):
    assert (await _get(monkeypatch, ["sample"], claims)).status_code == 403
