from dependency_injector.wiring import Provide, inject
from fastapi import Depends

from app.di.container import Container
from app.services.consultation_note import ConsultationNoteService


@inject
def get_consultation_note_service(
    service: ConsultationNoteService = Depends(
        Provide[Container.consultation_note.service]
    ),
) -> ConsultationNoteService:
    return service
