import os

# Set before any app import so pydantic-settings reads them.
os.environ.setdefault("HMS_DATABASE_URL", "sqlite+aiosqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379")
os.environ.setdefault("IAM_ISSUER", "https://test.example.com")
os.environ.setdefault("IAM_JWKS_URL", "https://test.example.com/.well-known/jwks.json")
os.environ.setdefault("FILENEST_API_KEY", "fn_test_key")
os.environ.setdefault("FILENEST_PROJECT_ID", "proj_test")
os.environ.setdefault("RATE_LIMIT__BACKEND", "memory")
# One process runs every test, so the per-minute limits would trip.
os.environ.setdefault("RATE_LIMIT__READ_LIMIT", "100000")
os.environ.setdefault("RATE_LIMIT__WRITE_LIMIT", "100000")
os.environ.setdefault("LOGGING__ENABLED", "false")
os.environ.setdefault("ROUTES__ENABLED", '["all"]')

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app, mount_routers

# httpx's ASGITransport does not run the lifespan, where routers are mounted.
mount_routers(app)


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as http:
        yield http
