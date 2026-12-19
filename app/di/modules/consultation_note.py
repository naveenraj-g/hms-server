from dependency_injector import containers, providers

from app.integrations.agents import create_agents_client
from app.integrations.fhir import create_fhir_client
from app.repository.consultation_note import ConsultationNoteRepository
from app.services.consultation_note import ConsultationNoteService


class ConsultationNoteContainer(containers.DeclarativeContainer):
    core = providers.DependenciesContainer()

    repository = providers.Factory(
        ConsultationNoteRepository, session_factory=core.database.provided.session
    )
    fhir_client = providers.Singleton(create_fhir_client)
    agents_client = providers.Singleton(create_agents_client)
    service = providers.Factory(
        ConsultationNoteService,
        repository=repository,
        fhir=fhir_client,
        agents=agents_client,
    )
