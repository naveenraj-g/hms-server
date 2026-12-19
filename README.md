# HMS Server

REST API for the hospital management system (FastAPI, PostgreSQL, Redis).

## Local development

Needs [uv](https://docs.astral.sh/uv/), [just](https://just.systems) and Docker.

```sh
cp .env.example .env   # then set the IAM URLs
just sync
just up                # Postgres on 5437, Redis on 6382
just migrate
just dev               # http://localhost:8002/docs
just test
```

## Containers

```sh
docker compose up -d --build                    # build and run the whole stack
docker compose -f docker-compose.prod.yml up -d # run the published image
```

Set `POSTGRES_PASSWORD` in `.env`, and make `IAM_JWKS_URL` / `IAM_ISSUER`
addresses the containers can reach (not `localhost`). Migrations run when the API
container starts.

Architecture and conventions: [CLAUDE.md](CLAUDE.md).
