dev:
    uv run uvicorn app.main:app --port 8002 --reload

start:
    uv run uvicorn app.main:app --host 0.0.0.0 --port 8002 --workers 2

# Install / update the virtual environment from uv.lock
sync:
    uv sync

# ── Local services ────────────────────────────────────────────────────────────

# Start Postgres + Redis
up:
    docker compose -f docker-compose.dev.yml up -d

down:
    docker compose -f docker-compose.dev.yml down

# ── Quality ───────────────────────────────────────────────────────────────────

test:
    uv run pytest tests/ -v

test-q:
    uv run pytest tests/ -q

# Usage: just test-k ward
test-k K:
    uv run pytest tests/ -k "{{K}}" -v

lint:
    uv run ruff check .
    uv run ruff format --check .

format:
    uv run ruff check --fix .
    uv run ruff format .

# ── Migrations ────────────────────────────────────────────────────────────────

migrate:
    uv run alembic upgrade head

migrate-down:
    uv run alembic downgrade -1

migrate-status:
    uv run alembic current

migrate-history:
    uv run alembic history --verbose

# Usage: just migrate-generate "add_ward_table"  (needs the database running)
migrate-generate NAME:
    uv run alembic revision --autogenerate -m "{{NAME}}"

migrate-stamp:
    uv run alembic stamp head

# ── VPS / Production ──────────────────────────────────────────────────────────

IMAGE := "ghcr.io/naveenraj-g/hms-backend"
TAG   := "latest"

# Once per machine; needs a GITHUB_TOKEN with write:packages
vps-login:
    echo $GITHUB_TOKEN | docker login ghcr.io -u naveenraj-g --password-stdin

vps-build:
    docker build -t {{IMAGE}}:{{TAG}} .

vps-push:
    docker push {{IMAGE}}:{{TAG}}

vps-release: vps-build vps-push

vps-up:
    docker compose -f docker-compose.prod.yml pull
    docker compose -f docker-compose.prod.yml up -d

vps-redeploy:
    docker compose -f docker-compose.prod.yml pull api
    docker compose -f docker-compose.prod.yml up -d --no-deps api

vps-down:
    docker compose -f docker-compose.prod.yml down

vps-logs:
    docker compose -f docker-compose.prod.yml logs -f

vps-logs-app:
    docker compose -f docker-compose.prod.yml logs -f api
