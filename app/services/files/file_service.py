from collections.abc import Awaitable

import httpx
from filenest import AsyncFileNest
from filenest.exceptions import FileNestError
from filenest.exceptions import NotFoundError as FileNestNotFoundError

from app.auth.models import AuthUser
from app.core.config import FileNestConfig
from app.core.logging import trace_methods
from app.errors.domain import BusinessRuleViolationError, NotFoundError
from app.errors.infrastructure import FileStorageError
from app.schemas.files import (
    DownloadUrlResponse,
    UploadConstraints,
    UploadTokenRequest,
    UploadTokenResponse,
)

# Metadata keys set on the upload token. FileNest lets them override whatever the
# uploading app sends, and returns them with the file; it does not return its own
# owner_org_id, so this is how a file's organization is known.
ORG_KEY = "hms_org_id"
USER_KEY = "hms_user_id"


@trace_methods
class FileService:
    def __init__(self, client: AsyncFileNest, config: FileNestConfig):
        self.client = client
        self.config = config

    async def create_upload_token(
        self, actor: AuthUser, request: UploadTokenRequest
    ) -> UploadTokenResponse:
        constraints = self._constraints(request)
        token = await self._call(
            self.client.upload_tokens.create(
                max_size=constraints.max_size,
                allowed_mime_types=constraints.allowed_mime_types,
                max_files=constraints.max_files,
                expires_in=min(
                    request.expires_in or self.config.upload_token_ttl,
                    self.config.upload_token_ttl,
                ),
                metadata={ORG_KEY: actor.org_id, USER_KEY: actor.sub},
                owner_org_id=actor.org_id,
                owner_user_id=actor.sub,
            )
        )
        return UploadTokenResponse(
            token=token.token,
            expires_at=token.expires_at,
            constraints=constraints,
        )

    async def get_download_url(
        self, actor: AuthUser, file_id: str
    ) -> DownloadUrlResponse:
        file = await self._call(self.client.files.get(file_id))
        if file.metadata.get(ORG_KEY) != actor.org_id:
            raise NotFoundError("File not found")
        url = await self._call(
            self.client.files.get_download_url(
                file_id, ttl=self.config.download_url_ttl
            )
        )
        return DownloadUrlResponse.model_validate(url)

    def _constraints(self, request: UploadTokenRequest) -> UploadConstraints:
        mime_types = request.allowed_mime_types or self.config.allowed_mime_types
        if refused := sorted(set(mime_types) - set(self.config.allowed_mime_types)):
            raise BusinessRuleViolationError(
                f"File types not allowed: {', '.join(refused)}"
            )
        return UploadConstraints(
            max_size=min(
                request.max_size or self.config.max_size, self.config.max_size
            ),
            allowed_mime_types=mime_types,
            max_files=min(
                request.max_files or self.config.max_files, self.config.max_files
            ),
        )

    async def _call[T](self, call: Awaitable[T]) -> T:
        try:
            return await call
        except FileNestNotFoundError as exc:
            raise NotFoundError("File not found") from exc
        # ValueError covers a response that is not the JSON the SDK expects.
        except (FileNestError, httpx.HTTPError, ValueError) as exc:
            raise FileStorageError(cause=exc) from exc
