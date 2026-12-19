"""Application settings.

Precedence, highest first: real env var > `.env` > `configs/config.yaml` +
`configs/cache.yaml` > field defaults. `.env` holds per-environment secrets
(database, Redis, IAM URLs); application behaviour lives in the two checked-in
YAML files. Nested fields are overridden with `__`, e.g. RATE_LIMIT__BACKEND=memory.
"""

from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}


class AppConfig(BaseModel):
    """FastAPI app metadata and interactive-docs exposure."""

    title: str = "HMS Server"
    version: str = "0.1.0"
    # Gates /docs, /redoc and /docs/scalar. /openapi.json is always served.
    docs_enabled: bool = True


class CorsConfig(BaseModel):
    """No CORSMiddleware is registered while `enabled` is false. Never combine
    `allow_origins: ["*"]` with `allow_credentials: true`: browsers reject it."""

    enabled: bool = False
    allow_origins: list[str] = Field(default_factory=list)
    allow_credentials: bool = False
    allow_methods: list[str] = Field(default_factory=lambda: ["*"])
    allow_headers: list[str] = Field(default_factory=lambda: ["*"])

    @model_validator(mode="after")
    def _reject_wildcard_with_credentials(self) -> "CorsConfig":
        if self.allow_credentials and "*" in self.allow_origins:
            raise ValueError(
                "cors.allow_credentials cannot be true while cors.allow_origins "
                "includes '*'. List explicit origins instead."
            )
        return self


class AuthConfig(BaseModel):
    # Signature algorithms PyJWT accepts; must match what the IAM signs with.
    algorithms: list[str] = Field(default_factory=lambda: ["EdDSA", "RS256"])


class DatabaseConfig(BaseModel):
    """SQLAlchemy async engine pool sizing (see app/core/database.py)."""

    pool_size: int = 5
    max_overflow: int = 10
    pool_pre_ping: bool = True
    pool_recycle: int = 1800


class RedisConfig(BaseModel):
    """Global Redis switch. `false` forces every Redis-backed dependent to its
    non-Redis fallback (see Settings._apply_redis_switch)."""

    enabled: bool = True


class RateLimitConfig(BaseModel):
    # "redis" is shared across instances; "memory" is per process.
    backend: Literal["redis", "memory"] = "redis"
    read_limit: int = 100
    write_limit: int = 20
    window_seconds: int = 60


class PaginationConfig(BaseModel):
    """Defaults for the shared ListParams dependency (app/core/pagination.py)."""

    default_limit: int = 50
    max_limit: int = 200


class FileNestConfig(BaseModel):
    """File storage (see app/integrations/filenest). Credentials are in .env."""

    base_url: str = "https://api.filenest.io"
    timeout_seconds: float = 10.0
    max_retries: int = Field(default=1, ge=0)
    upload_token_ttl: int = Field(default=600, ge=60, le=86400)
    download_url_ttl: int = Field(default=900, ge=60, le=86400)
    # Below 5 MiB on purpose: FileNest's SDKs switch to multipart there, and its
    # multipart upload drops the token metadata that marks a file's organization.
    max_size: int = Field(default=5 * 1024 * 1024 - 1, ge=1, lt=5 * 1024 * 1024)
    allowed_mime_types: list[str] = Field(
        default_factory=lambda: ["image/jpeg", "image/png", "application/pdf"]
    )
    max_files: int = Field(default=5, ge=1)


class FhirConfig(BaseModel):
    """The FHIR server (see app/integrations/fhir). It is called with the caller's own
    token, so it applies its own permissions and organization to every request."""

    base_url: str = "http://localhost:8001/api/fhir/v1"
    # The FHIR server validates every write, and its validator can take seconds.
    timeout_seconds: float = 60.0


class AgentsConfig(BaseModel):
    """The AI agents service (see app/integrations/agents). Called with the doctor's own
    token, like the FHIR server. The model calls are slow, hence the long timeout."""

    base_url: str = "http://localhost:8018"
    timeout_seconds: float = 180.0


class RoutesConfig(BaseModel):
    # Which routers are mounted under /api/v1 at startup. ["all"] mounts every
    # router exported by app.routers. Not listed = not mounted.
    enabled: list[str] = Field(default_factory=list)


class ConsoleLogConfig(BaseModel):
    """stdout handler. Its line format is `logging.format`."""

    enabled: bool = True


class FileLogConfig(BaseModel):
    """One rotating file per level in `levels`, each holding only that level
    (`error` also takes CRITICAL). Rotated at midnight, `retention_days` TTL."""

    enabled: bool = False
    path: str = "logs"
    levels: list[str] = Field(
        default_factory=lambda: ["debug", "info", "warning", "error"]
    )
    retention_days: int = Field(default=7, ge=1)
    format: Literal["json", "console"] = "json"

    @field_validator("levels", mode="before")
    @classmethod
    def _normalise_levels(cls, v):
        if not isinstance(v, list):
            return v
        names = [str(x).upper() for x in v]
        bad = [n for n in names if n not in _LOG_LEVELS]
        if bad:
            raise ValueError(
                f"logging.file.levels has unknown level(s) {bad}; "
                f"valid: {sorted(_LOG_LEVELS)}"
            )
        return [n.lower() for n in names]

    @field_validator("format", mode="before")
    @classmethod
    def _normalise_format(cls, v):
        return v.lower() if isinstance(v, str) else v


class LogConfig(BaseModel):
    """Consumed by app.core.logging, the access log and the query listeners."""

    # Master switch. false silences the application's logging.
    enabled: bool = True
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    format: Literal["json", "console"] = "json"

    @field_validator("level", "format", mode="before")
    @classmethod
    def _normalise_case(cls, v):
        if isinstance(v, str):
            return v.upper() if v.upper() in _LOG_LEVELS else v.lower()
        return v

    console: ConsoleLogConfig = Field(default_factory=ConsoleLogConfig)
    file: FileLogConfig = Field(default_factory=FileLogConfig)

    # Logs full request payloads at DEBUG. This is patient data: local only.
    debug_payloads: bool = False
    # Statements slower than this log a `db.slow_query` WARNING.
    slow_query_ms: int = 500
    # Log every SQL statement at DEBUG.
    sql_echo: bool = False
    # Uvicorn's own per-request line, in addition to our `http.request` line.
    uvicorn_access: bool = False
    # Keys masked by log_payload(), case-insensitive, at any depth.
    redact: list[str] = Field(
        default_factory=lambda: ["authorization", "token", "password", "secret"]
    )


class Settings(BaseSettings):
    ENVIRONMENT: str = "development"
    HMS_DATABASE_URL: str
    # Only required while redis.enabled is true.
    REDIS_URL: str | None = None

    # IAM (BetterAuth): JWTs are verified against its JWKS.
    IAM_JWKS_URL: str
    IAM_ISSUER: str

    # FileNest. Only required while the "files" router is mounted.
    FILENEST_API_KEY: SecretStr | None = None
    FILENEST_PROJECT_ID: str | None = None

    app: AppConfig = Field(default_factory=AppConfig)
    cors: CorsConfig = Field(default_factory=CorsConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    redis: RedisConfig = Field(default_factory=RedisConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    pagination: PaginationConfig = Field(default_factory=PaginationConfig)
    routes: RoutesConfig = Field(default_factory=RoutesConfig)
    filenest: FileNestConfig = Field(default_factory=FileNestConfig)
    fhir: FhirConfig = Field(default_factory=FhirConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    logging: LogConfig = Field(default_factory=LogConfig)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        # .env also carries docker-compose-only keys (POSTGRES_*, *_PORT).
        extra="ignore",
    )

    @model_validator(mode="after")
    def _apply_redis_switch(self) -> "Settings":
        if not self.redis.enabled:
            self.rate_limit.backend = "memory"
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # The encoding is explicit: the platform default on Windows (cp1252)
        # fails on any non-ASCII byte in the committed YAML.
        yaml_sources = [
            YamlConfigSettingsSource(
                settings_cls, yaml_file=path, yaml_file_encoding="utf-8"
            )
            for path in ("configs/config.yaml", "configs/cache.yaml")
        ]
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            *yaml_sources,
            file_secret_settings,
        )


settings = Settings()
