from dependency_injector import containers, providers

from app.core.config import settings
from app.integrations.filenest import create_filenest_client
from app.services.files import FileService


class FilesContainer(containers.DeclarativeContainer):
    filenest_client = providers.Singleton(create_filenest_client)

    file_service = providers.Factory(
        FileService, client=filenest_client, config=settings.filenest
    )
