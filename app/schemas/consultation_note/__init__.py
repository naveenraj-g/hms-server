"""Request and response models of the consultation note.

Everything the doctor sees is plain text; a test or a medicine picked from the clinic's list also carries
its code (`display_code`, plus `display_system` for a medicine) next to `display`.
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.models.consultation_note import (
    AiRunKind,
    AiRunStatus,
    NoteItemKind,
    NoteItemOrigin,
    NoteItemState,
    NoteStatus,
    TranscriptSource,
)

Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, max_length=5000)]
Line = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# -- SOAP --------------------------------------------------------------------------


class Subjective(Strict):
    chief_complaint: Long = ""
    history_of_present_illness: Long = ""
    associated_symptoms: list[Line] = Field(default_factory=list, max_length=50)


class Objective(Strict):
    observations: list[Line] = Field(default_factory=list, max_length=50)


class Assessment(Strict):
    possible_conditions: list[Line] = Field(default_factory=list, max_length=50)
    clinical_reasoning: Long = ""


class Plan(Strict):
    next_steps: list[Line] = Field(default_factory=list, max_length=50)
    when_to_seek_care: Long = ""


class SoapNote(Strict):
    subjective: Subjective = Field(default_factory=Subjective)
    objective: Objective = Field(default_factory=Objective)
    assessment: Assessment = Field(default_factory=Assessment)
    plan: Plan = Field(default_factory=Plan)
    summary: Long = ""


# -- Items: the text fields of each kind -------------------------------------------


class ItemText(Strict):
    """Fields every kind has. `display` is the main text."""

    display: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
    ]
    note: Long | None = None


class ConditionData(ItemText):
    clinical_status: Short | None = None
    verification_status: Short | None = None
    severity: Short | None = None
    onset: Short | None = None


class ObservationData(ItemText):
    value: Short | None = None
    unit: Short | None = None
    status: Short | None = None
    effective: Short | None = None
    interpretation: Short | None = None


# The code systems a medicine's code may come from (the clinic's medicine list uses RxNorm and SNOMED CT). The browser
# names the system, but only one of these is accepted, so a made-up system never reaches the FHIR server.
MEDICATION_CODE_SYSTEMS = (
    "http://www.nlm.nih.gov/research/umls/rxnorm",
    "http://snomed.info/sct",
)


class MedicationRequestData(ItemText):
    # The code of the medicine the doctor picked from the clinic's list, and the code system it is in. `display` stays
    # the name (the text of the medicine); `display_official` is the code system's own wording for it (coding.display).
    display_code: Short | None = None
    display_system: Short | None = None
    display_official: Short | None = None
    dose: Short | None = None
    frequency: Short | None = None
    duration: Short | None = None
    route: Short | None = None
    status: Short | None = None
    intent: Short | None = None
    priority: Short | None = None
    reason: Short | None = None
    patient_instruction: Long | None = None

    @model_validator(mode="after")
    def _code_and_system_go_together(self):
        if bool(self.display_code) != bool(self.display_system):
            raise ValueError("display_code and display_system must be given together")
        if self.display_system and self.display_system not in MEDICATION_CODE_SYSTEMS:
            raise ValueError("display_system is not a code system accepted for medicines")
        return self


class ServiceRequestData(ItemText):
    status: Short | None = None
    intent: Short | None = None
    priority: Short | None = None
    category: Short | None = None
    # The SNOMED code of the category the doctor picked from the terminology search
    # (the system is fixed by the server, never sent by the browser).
    category_code: Short | None = None
    # The LOINC code of the test or scan the doctor picked from the clinic's list (the system is fixed by the
    # server, never sent by the browser). `display` stays the name.
    display_code: Short | None = None
    # LOINC's own name for that code: it goes on the coding's `display`, while `display` (the everyday name) is the order's text.
    display_official: Short | None = None
    reason: Short | None = None
    patient_instruction: Long | None = None


ITEM_DATA: dict[NoteItemKind, type[ItemText]] = {
    NoteItemKind.condition: ConditionData,
    NoteItemKind.observation: ObservationData,
    NoteItemKind.medication_request: MedicationRequestData,
    NoteItemKind.service_request: ServiceRequestData,
}


# -- Requests ----------------------------------------------------------------------


class CreateNoteRequest(Strict):
    appointment_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    patient_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    encounter_id: Annotated[str, StringConstraints(max_length=64)] | None = None
    with_ai: bool = Field(
        False, description="True when an AI agent will send suggestions."
    )


class SaveDraftRequest(Strict):
    soap: SoapNote
    expected_version: int = Field(
        ge=0, description="`draft.version` you loaded; a mismatch is a 409."
    )


class AddItemRequest(Strict):
    kind: NoteItemKind
    data: dict[str, Any]
    key: UUID | None = Field(None, description="Your own id, so a retry is safe.")


class UpdateItemRequest(Strict):
    data: dict[str, Any] | None = Field(
        None, description="Replaces the item's text fields."
    )
    review_state: NoteItemState | None = None


class TranscriptTurn(Strict):
    speaker: Annotated[str, StringConstraints(max_length=32)]
    text: Annotated[str, StringConstraints(max_length=5000)]
    time: datetime | None = None


class AddTranscriptRequest(Strict):
    source: TranscriptSource
    language: Annotated[str, StringConstraints(max_length=16)] | None = None
    turns: list[TranscriptTurn] | None = Field(None, max_length=5000)
    raw_text: Annotated[str, StringConstraints(max_length=200_000)] | None = Field(
        None, description="What was heard before speakers were told apart."
    )
    file_id: Annotated[str, StringConstraints(max_length=128)] | None = None


class AnalyzeRequest(Strict):
    transcript_id: int = Field(ge=1, description="A stored transcript of this note.")


class IngestItem(Strict):
    kind: NoteItemKind
    data: dict[str, Any]


class IngestAiRunRequest(Strict):
    """What an AI agent sends back (service-to-service, `consultation_note:ingest`)."""

    kind: AiRunKind
    status: AiRunStatus = AiRunStatus.succeeded
    model: Short | None = None
    prompt_version: Short | None = None
    transcript_id: int | None = None
    soap: SoapNote | None = None
    items: list[IngestItem] = Field(default_factory=list, max_length=200)
    error: Long | None = None


class AcceptNoteRequest(Strict):
    idempotency_key: (
        Annotated[str, StringConstraints(min_length=8, max_length=64)] | None
    ) = Field(
        None,
        description="Send the same key when retrying; the first result is returned.",
    )
    change_reason: (
        Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None
    ) = Field(None, description="Required from the second version on.")


# -- Responses ---------------------------------------------------------------------


class DraftOut(BaseModel):
    soap: SoapNote
    version: int
    updated_at: datetime | None = None


class ItemOut(BaseModel):
    key: UUID
    kind: NoteItemKind
    origin: NoteItemOrigin
    review_state: NoteItemState
    data: dict[str, Any]
    ai_data: dict[str, Any] | None = None
    position: int
    fhir_resource_id: str | None = None


class NoteOut(BaseModel):
    note_id: int
    appointment_id: str
    patient_id: str
    encounter_id: str | None = None
    status: NoteStatus
    version_no: int = Field(0, description="The newest accepted version; 0 = none yet.")
    latest_transcript_id: int | None = Field(
        None, description="The newest stored conversation, for asking the AI again."
    )
    draft: DraftOut
    items: list[ItemOut]
    ai_soap: SoapNote | None = Field(
        None, description="The newest SOAP the AI proposed, for the side panel."
    )
    created_at: datetime | None = None
    updated_at: datetime | None = None


class AiRunOut(BaseModel):
    run_id: int
    kind: AiRunKind
    status: AiRunStatus
    model: str | None = None
    prompt_version: str | None = None
    error: str | None = None
    created_at: datetime | None = None


class TranscriptOut(BaseModel):
    transcript_id: int
    source: TranscriptSource
    language: str | None = None
    turns: list[dict[str, Any]] | None = None
    raw_text: str | None = None
    file_id: str | None = None
    created_at: datetime | None = None


class VersionSummary(BaseModel):
    version_no: int
    composition_id: str
    replaces_composition_id: str | None = None
    accepted_by: str
    accepted_at: datetime
    change_reason: str | None = None


class VersionOut(VersionSummary):
    content: dict[str, Any]
