from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from dependency_injector import providers
from filenest.exceptions import AuthenticationError, NetworkError, NotFoundError

from app.auth import dependencies
from app.core.config import settings
from app.di.container import container

NOW = datetime(2030, 1, 1, tzinfo=UTC)
CLAIMS = {
    "sub": "u1",
    "activeOrganizationId": "o1",
    "permissions": ["file:create", "file:read"],
}
AUTH = {"Authorization": "Bearer t"}
TOKEN_URL = "/api/v1/files/upload-token"
DOWNLOAD_URL = "/api/v1/files/f1/download-url"


@pytest.fixture
def claims(monkeypatch):
    current = dict(CLAIMS)
    monkeypatch.setattr(dependencies, "decode_token", lambda _: current)
    return current


@pytest.fixture
def filenest():
    fake = SimpleNamespace(
        upload_tokens=SimpleNamespace(
            create=AsyncMock(
                return_value=SimpleNamespace(token="fn_upload_token_x", expires_at=NOW)
            )
        ),
        files=SimpleNamespace(
            get=AsyncMock(return_value=SimpleNamespace(metadata={"hms_org_id": "o1"})),
            get_download_url=AsyncMock(
                return_value=SimpleNamespace(url="https://s/f1", expires_at=NOW)
            ),
        ),
    )
    with container.files.filenest_client.override(providers.Object(fake)):
        yield fake


async def test_upload_token_is_owned_by_the_caller(client, claims, filenest):
    response = await client.post(TOKEN_URL, headers=AUTH)
    assert response.status_code == 200
    assert response.json()["token"] == "fn_upload_token_x"
    sent = filenest.upload_tokens.create.await_args.kwargs
    assert sent["owner_org_id"] == "o1"
    assert sent["metadata"] == {"hms_org_id": "o1", "hms_user_id": "u1"}
    assert sent["max_size"] == settings.filenest.max_size


async def test_upload_limits_can_only_be_narrowed(client, claims, filenest):
    body = {"max_size": 10**12, "max_files": 1, "expires_in": 86400, "metadata": {}}
    response = await client.post(TOKEN_URL, headers=AUTH, json=body)
    assert response.status_code == 200
    sent = filenest.upload_tokens.create.await_args.kwargs
    assert sent["max_size"] == settings.filenest.max_size
    assert sent["max_files"] == 1
    assert sent["expires_in"] == settings.filenest.upload_token_ttl


async def test_disallowed_file_type_is_422(client, claims, filenest):
    body = {"allowed_mime_types": ["text/html"]}
    response = await client.post(TOKEN_URL, headers=AUTH, json=body)
    assert response.status_code == 422
    filenest.upload_tokens.create.assert_not_awaited()


async def test_download_url(client, claims, filenest):
    response = await client.get(DOWNLOAD_URL, headers=AUTH)
    assert response.status_code == 200
    assert response.json()["url"] == "https://s/f1"


@pytest.mark.parametrize("metadata", [{"hms_org_id": "o2"}, {}])
async def test_file_of_another_organization_is_404(client, claims, filenest, metadata):
    filenest.files.get.return_value = SimpleNamespace(metadata=metadata)
    response = await client.get(DOWNLOAD_URL, headers=AUTH)
    assert response.status_code == 404
    filenest.files.get_download_url.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "status"),
    [(NotFoundError(), 404), (AuthenticationError(), 502), (NetworkError(), 502)],
)
async def test_filenest_failures(client, claims, filenest, error, status):
    filenest.files.get.side_effect = error
    response = await client.get(DOWNLOAD_URL, headers=AUTH)
    assert response.status_code == status


async def test_unsafe_file_id_is_rejected(client, claims, filenest):
    response = await client.get("/api/v1/files/a%3Fttl=1/download-url", headers=AUTH)
    assert response.status_code == 422
    filenest.files.get.assert_not_awaited()


async def test_missing_permission_is_403(client, claims, filenest):
    claims["permissions"] = []
    assert (await client.post(TOKEN_URL, headers=AUTH)).status_code == 403
    assert (await client.get(DOWNLOAD_URL, headers=AUTH)).status_code == 403
