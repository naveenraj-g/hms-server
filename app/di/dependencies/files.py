from dependency_injector.wiring import Provide, inject
from fastapi import Depends

from app.di.container import Container
from app.services.files import FileService


@inject
def get_file_service(
    service: FileService = Depends(Provide[Container.files.file_service]),
) -> FileService:
    return service
