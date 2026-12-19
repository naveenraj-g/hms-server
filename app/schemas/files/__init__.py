from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class UploadTokenRequest(BaseModel):
    """Every field is optional and can only narrow the server's limits."""

    # Extra fields are ignored: FileNest's React SDK posts its own body shape.
    max_size: int | None = Field(None, ge=1, description="Largest file, in bytes.")
    allowed_mime_types: list[str] | None = Field(None, min_length=1)
    max_files: int | None = Field(None, ge=1)
    expires_in: int | None = Field(None, ge=60, description="Lifetime in seconds.")


class UploadConstraints(BaseModel):
    max_size: int
    allowed_mime_types: list[str]
    max_files: int


class UploadTokenResponse(BaseModel):
    token: str
    expires_at: datetime
    constraints: UploadConstraints


class DownloadUrlResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    url: str
    expires_at: datetime
