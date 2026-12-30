from uuid import UUID

from fastapi import APIRouter, Depends, Path

from app.auth.models import AuthUser
from app.auth.rbac import require_permission
from app.core.logging import get_logger
from app.di.dependencies.consultation_note import get_consultation_note_service
from app.schemas.consultation_note import (
    AcceptNoteRequest,
    AddItemRequest,
    AddTranscriptRequest,
    AiRunOut,
    AnalyzeRequest,
    CreateNoteRequest,
    IngestAiRunRequest,
    ItemOut,
    NoteOut,
    SaveDraftRequest,
    TranscriptOut,
    UpdateItemRequest,
    VersionOut,
    VersionSummary,
)
from app.services.consultation_note import ConsultationNoteService

router = APIRouter(prefix="/consultation-notes", tags=["Consultation notes"])
logger = get_logger(__name__)

_NOT_FOUND = {404: {"description": "No such note (or it belongs to another doctor)."}}
_CONFLICT = {
    409: {"description": "The note changed elsewhere, or is already accepted."}
}
NoteId = Path(ge=1, description="The note's public id.")


@router.post(
    "",
    operation_id="create_consultation_note",
    summary="Start a consultation note",
    description=(
        "Starts the doctor's note for one appointment. Asking again for the same "
        "appointment returns the note that already exists."
    ),
    response_model=NoteOut,
    responses=_CONFLICT,
)
async def create_note(
    request: CreateNoteRequest,
    actor: AuthUser = Depends(require_permission("consultation_note", "create")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.create_consultation_note")
    return await service.create_note(actor, request)


@router.get(
    "/by-appointment/{appointment_id}",
    operation_id="get_consultation_note_by_appointment",
    summary="Find the note of an appointment",
    response_model=NoteOut,
    responses=_NOT_FOUND,
)
async def get_note_by_appointment(
    appointment_id: str = Path(min_length=1, max_length=64),
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.get_consultation_note_by_appointment")
    return await service.get_note_by_appointment(actor, appointment_id)


@router.get(
    "/by-stay/{encounter_id}",
    operation_id="get_consultation_note_by_stay",
    summary="Find the note of an inpatient stay",
    response_model=NoteOut,
    responses=_NOT_FOUND,
)
async def get_note_by_stay(
    encounter_id: str = Path(min_length=1, max_length=64),
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.get_consultation_note_by_stay")
    return await service.get_note_by_stay(actor, encounter_id)


@router.get(
    "/{note_id}",
    operation_id="get_consultation_note",
    summary="Get a consultation note",
    description=(
        "The draft, its items (suggested, confirmed and rejected) and the newest "
        "SOAP the AI proposed."
    ),
    response_model=NoteOut,
    responses=_NOT_FOUND,
)
async def get_note(
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.get_consultation_note")
    return await service.get_note(actor, note_id)


@router.put(
    "/{note_id}/draft",
    operation_id="save_consultation_note_draft",
    summary="Save the SOAP draft",
    description=(
        "Replaces the SOAP draft. Send the `draft.version` you loaded; if someone "
        "saved in between, the answer is 409 and nothing is overwritten."
    ),
    response_model=NoteOut,
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def save_draft(
    request: SaveDraftRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "update")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.save_consultation_note_draft")
    return await service.save_draft(actor, note_id, request)


@router.post(
    "/{note_id}/items",
    operation_id="add_consultation_note_item",
    summary="Add an item to the note",
    description=(
        "A condition, observation, medicine or order the doctor writes. Sending the "
        "same `key` again returns the item already stored."
    ),
    response_model=ItemOut,
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def add_item(
    request: AddItemRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "update")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.add_consultation_note_item")
    return await service.add_item(actor, note_id, request)


@router.patch(
    "/{note_id}/items/{key}",
    operation_id="update_consultation_note_item",
    summary="Edit, confirm or reject an item",
    description=(
        "`review_state: confirmed` moves an AI suggestion into the note; `rejected` "
        "dismisses it (or removes one the doctor added). `data` replaces the text fields."
    ),
    response_model=ItemOut,
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def update_item(
    request: UpdateItemRequest,
    note_id: int = NoteId,
    key: UUID = Path(),
    actor: AuthUser = Depends(require_permission("consultation_note", "update")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.update_consultation_note_item")
    return await service.update_item(actor, note_id, key, request)


@router.post(
    "/{note_id}/transcripts",
    operation_id="add_consultation_note_transcript",
    summary="Store the conversation",
    response_model=TranscriptOut,
    responses={**_NOT_FOUND, **_CONFLICT},
)
async def add_transcript(
    request: AddTranscriptRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "update")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.add_consultation_note_transcript")
    return await service.add_transcript(actor, note_id, request)


@router.get(
    "/{note_id}/transcripts/{transcript_id}",
    operation_id="get_consultation_note_transcript",
    summary="Get a stored conversation",
    response_model=TranscriptOut,
    responses=_NOT_FOUND,
)
async def get_transcript(
    note_id: int = NoteId,
    transcript_id: int = Path(ge=1),
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.get_consultation_note_transcript")
    return await service.get_transcript(actor, note_id, transcript_id)


@router.get(
    "/{note_id}/ai-runs",
    operation_id="list_consultation_note_ai_runs",
    summary="What the AI returned",
    response_model=list[AiRunOut],
    responses=_NOT_FOUND,
)
async def list_ai_runs(
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.list_consultation_note_ai_runs")
    return await service.list_ai_runs(actor, note_id)


@router.post(
    "/{note_id}/ai-runs",
    operation_id="ingest_consultation_note_ai_run",
    summary="Send the AI's result (agents only)",
    description=(
        "For the AI service, with its own `consultation_note:ingest` permission. "
        "Stores the run as returned and adds its items as suggestions; the doctor's "
        "draft is never changed by it."
    ),
    response_model=AiRunOut,
    responses={404: {"description": "No such note in the caller's organization."}},
)
async def ingest_ai_run(
    request: IngestAiRunRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "ingest")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.ingest_consultation_note_ai_run")
    return await service.ingest_ai_run(actor, note_id, request)


@router.post(
    "/{note_id}/accept",
    operation_id="accept_consultation_note",
    summary="Accept the note into the patient record",
    description=(
        "Writes the confirmed items as FHIR resources and the note as a Composition, "
        "and stores the result as the next version. Sending the same `idempotency_key` "
        "again returns the first result. From the second version on, `change_reason` "
        "is required and the new Composition replaces the old one (which stays)."
    ),
    response_model=VersionOut,
    responses={
        **_NOT_FOUND,
        **_CONFLICT,
        422: {"description": "The note is empty, or the FHIR server refused a record."},
        502: {"description": "The FHIR server is unavailable. Safe to try again."},
    },
)
async def accept_note(
    request: AcceptNoteRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "accept")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.accept_consultation_note")
    return await service.accept_note(actor, note_id, request)


@router.get(
    "/{note_id}/versions",
    operation_id="list_consultation_note_versions",
    summary="Accepted versions of the note",
    response_model=list[VersionSummary],
    responses=_NOT_FOUND,
)
async def list_versions(
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.list_consultation_note_versions")
    return await service.list_versions(actor, note_id)


@router.get(
    "/{note_id}/versions/{version_no}",
    operation_id="get_consultation_note_version",
    summary="One accepted version, as it was",
    response_model=VersionOut,
    responses=_NOT_FOUND,
)
async def get_version(
    note_id: int = NoteId,
    version_no: int = Path(ge=1),
    actor: AuthUser = Depends(require_permission("consultation_note", "read")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.get_consultation_note_version")
    return await service.get_version(actor, note_id, version_no)


@router.post(
    "/{note_id}/analyze",
    operation_id="analyze_consultation_note_transcript",
    summary="Ask the AI to read a conversation",
    description=(
        "Sends a stored transcript to the AI agents (SOAP note, assessment and clinical "
        "extraction in one call, with the caller's own token) and records the answer as "
        "suggestions. The doctor's draft is not changed. Running it again only adds what "
        "the note does not already have."
    ),
    response_model=AiRunOut,
    responses={**_NOT_FOUND, 502: {"description": "The AI service failed."}},
)
async def analyze(
    request: AnalyzeRequest,
    note_id: int = NoteId,
    actor: AuthUser = Depends(require_permission("consultation_note", "update")),
    service: ConsultationNoteService = Depends(get_consultation_note_service),
):
    logger.info("route.analyze_consultation_note_transcript")
    return await service.analyze(actor, note_id, request)
