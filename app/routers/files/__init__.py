from fastapi import APIRouter, Depends, Path

from app.auth.models import AuthUser
from app.auth.rbac import require_permission
from app.core.logging import get_logger
from app.di.dependencies.files import get_file_service
from app.schemas.files import (
    DownloadUrlResponse,
    UploadTokenRequest,
    UploadTokenResponse,
)
from app.services.files import FileService

router = APIRouter(prefix="/files", tags=["Files"])
logger = get_logger(__name__)

_UPSTREAM = {502: {"description": "File storage is unavailable or refused the call."}}


@router.post(
    "/upload-token",
    operation_id="create_file_upload_token",
    summary="Get an upload token",
    description=(
        "A short-lived FileNest token that lets a web or mobile app upload files "
        "directly, without the API key. The body is optional."
    ),
    response_model=UploadTokenResponse,
    responses=_UPSTREAM,
)
async def create_upload_token(
    request: UploadTokenRequest | None = None,
    actor: AuthUser = Depends(require_permission("file", "create")),
    service: FileService = Depends(get_file_service),
):
    logger.info("route.create_file_upload_token")
    return await service.create_upload_token(actor, request or UploadTokenRequest())


@router.get(
    "/{file_id}/download-url",
    operation_id="get_file_download_url",
    summary="Get a download URL",
    description=(
        "A short-lived URL for one file uploaded by the caller's organization. "
        "Any other file is a 404."
    ),
    response_model=DownloadUrlResponse,
    responses={404: {"description": "File not found."}, **_UPSTREAM},
)
async def get_download_url(
    # The id goes into FileNest's URL path, so no dots, slashes or queries.
    file_id: str = Path(pattern=r"^[A-Za-z0-9_-]{1,128}$"),
    actor: AuthUser = Depends(require_permission("file", "read")),
    service: FileService = Depends(get_file_service),
):
    logger.info("route.get_file_download_url")
    return await service.get_download_url(actor, file_id)
