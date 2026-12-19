import pytest

from app.main import app


async def test_health(client):
    response = await client.get("/health", headers={"X-Request-ID": "abc"})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "req_id": "abc"}
    assert response.headers["X-Request-ID"] == "abc"


async def test_unknown_path_uses_the_error_body(client):
    response = await client.get("/nope")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "HTTP_ERROR"


def test_openapi_health_needs_no_token():
    assert app.openapi()["paths"]["/health"]["get"]["security"] == []


@pytest.mark.parametrize("path", ["/openapi.json", "/docs", "/docs/scalar"])
async def test_docs_are_served(client, path):
    assert (await client.get(path)).status_code == 200
