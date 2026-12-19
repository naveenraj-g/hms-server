from dependency_injector import containers, providers

from app.di.core import CoreContainer
from app.di.modules.consultation_note import ConsultationNoteContainer
from app.di.modules.files import FilesContainer


class Container(containers.DeclarativeContainer):
    wiring_config = containers.WiringConfiguration(packages=["app.di.dependencies"])

    core = providers.Container(CoreContainer)

    # One block per domain module (see app/di/modules/__init__.py):
    #   ward = providers.Container(WardContainer, core=core)
    files = providers.Container(FilesContainer)
    consultation_note = providers.Container(ConsultationNoteContainer, core=core)


# The one process-wide container. It lives here, not in app/main.py, so modules
# outside the FastAPI Depends chain can import it without a circular import.
container = Container()
