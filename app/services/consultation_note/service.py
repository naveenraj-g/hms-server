import asyncio
from collections.abc import Awaitable, Sequence
from datetime import UTC, datetime
from uuid import UUID, uuid4

from pydantic import ValidationError

from app.auth.models import AuthUser
from app.core.logging import get_logger, trace_methods
from app.errors.base import ApplicationError
from app.errors.domain import (
    BusinessRuleViolationError,
    NotFoundError,
    ResourceConflictError,
)
from app.errors.infrastructure import AgentServiceError
from app.integrations.agents import AgentsClient
from app.integrations.fhir import FhirClient
from app.models.consultation_note import (
    AiRunKind,
    AiRunStatus,
    ConsultationNote,
    NoteAiRun,
    NoteItem,
    NoteItemKind,
    NoteItemOrigin,
    NoteItemState,
    NoteStatus,
    NoteTranscript,
    NoteVersion,
)
from app.repository.consultation_note import ConsultationNoteRepository
from app.schemas.consultation_note import (
    ITEM_DATA,
    AcceptNoteRequest,
    AddItemRequest,
    AddTranscriptRequest,
    AiRunOut,
    AnalyzeRequest,
    CreateNoteRequest,
    DraftOut,
    IngestAiRunRequest,
    IngestItem,
    ItemOut,
    NoteOut,
    SaveDraftRequest,
    SoapNote,
    TranscriptOut,
    UpdateItemRequest,
    VersionOut,
    VersionSummary,
)
from app.services.consultation_note import agent_mapping
from app.services.consultation_note import fhir_mapping as fm

logger = get_logger(__name__)

# What a run made by `analyze` is labelled with (the agent does not report its model).
WORKFLOW_MODEL = "consultation-workflow"


def normalise(text: str) -> str:
    """Lower-case and squeeze spaces: the key two suggestions are compared by."""
    return " ".join(text.lower().split())


def clean_item_data(kind: NoteItemKind, data: dict) -> dict:
    """The item's fields checked for its kind; empty fields are dropped."""
    try:
        return ITEM_DATA[kind].model_validate(data).model_dump(exclude_none=True)
    except ValidationError as exc:
        raise BusinessRuleViolationError(
            "The item is not valid",
            details=[
                {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
                for e in exc.errors(
                    include_url=False, include_context=False, include_input=False
                )
            ],
        ) from exc


async def _together[T](calls: Sequence[Awaitable[T]]) -> list[T]:
    """Runs the calls at the same time and returns their results in order. If any
    fails, the others still finish (they are safe to repeat), then the first error is raised."""
    results = await asyncio.gather(*calls, return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    return list(results)  # type: ignore[arg-type]


@trace_methods
class ConsultationNoteService:
    """The doctor's working draft of a consultation note.

    A note belongs to the doctor who started it: for everyone else it does not
    exist (404). The AI agent writes suggestions through `ingest_ai_run`, which is
    the one call that is not limited to the owner.
    """

    def __init__(
        self,
        repository: ConsultationNoteRepository,
        fhir: FhirClient,
        agents: AgentsClient,
    ):
        self.repository = repository
        self.fhir = fhir
        self.agents = agents

    # -- notes -----------------------------------------------------------------

    async def create_note(self, actor: AuthUser, request: CreateNoteRequest) -> NoteOut:
        if request.appointment_id is None:
            await self._check_stay(actor, request)
        note, _ = await self.repository.create_note(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            appointment_id=request.appointment_id,
            patient_id=request.patient_id,
            encounter_id=request.encounter_id,
            status=(
                NoteStatus.waiting_for_ai if request.with_ai else NoteStatus.in_review
            ),
        )
        if note.owner_user_id != actor.sub:
            raise ResourceConflictError(
                "Another doctor already started a note for this "
                + ("appointment" if request.appointment_id else "inpatient stay")
            )
        if note.patient_id != request.patient_id:
            raise ResourceConflictError("This note belongs to a different patient")
        return await self._out(note)

    async def get_note(self, actor: AuthUser, note_id: int) -> NoteOut:
        return await self._out(await self._owned(actor, note_id))

    async def get_note_by_appointment(
        self, actor: AuthUser, appointment_id: str
    ) -> NoteOut:
        note = await self.repository.get_note_by_appointment(
            actor.org_id, appointment_id
        )
        if note is None or note.owner_user_id != actor.sub:
            raise NotFoundError("Consultation note not found")
        return await self._out(note)

    async def get_note_by_stay(self, actor: AuthUser, encounter_id: str) -> NoteOut:
        note = await self.repository.get_note_by_stay(actor.org_id, encounter_id)
        if note is None or note.owner_user_id != actor.sub:
            raise NotFoundError("Consultation note not found")
        return await self._out(note)

    async def _check_stay(self, actor: AuthUser, request: CreateNoteRequest) -> None:
        """A note for an inpatient stay: the Encounter must be an inpatient one (class
        IMP), in progress, for this patient, and this doctor must be on it. The ids come
        from the browser, so they are checked against the record."""
        encounter = await self.fhir.read(actor, "Encounter", str(request.encounter_id))
        if (encounter.get("class") or {}).get("code") != "IMP":
            raise BusinessRuleViolationError("This is not an inpatient stay")
        if (encounter.get("subject") or {}).get("reference") != (
            f"Patient/{request.patient_id}"
        ):
            raise BusinessRuleViolationError("The stay belongs to a different patient")
        if encounter.get("status") != "in-progress":
            raise BusinessRuleViolationError("The patient is not in the hospital now")
        practitioner_id = await self._practitioner_id(actor)
        doctors = {
            (p.get("individual") or {}).get("reference")
            for p in encounter.get("participant") or []
        }
        if f"Practitioner/{practitioner_id}" not in doctors:
            raise BusinessRuleViolationError("This is not your patient")

    async def save_draft(
        self, actor: AuthUser, note_id: int, request: SaveDraftRequest
    ) -> NoteOut:
        note = await self._editable(actor, note_id)
        await self._reopen(actor, note)
        version = await self.repository.save_draft(
            tenant_id=actor.org_id,
            note_pk=note.id,
            actor_id=actor.sub,
            soap=request.soap.model_dump(),
            expected_version=request.expected_version,
        )
        if version is None:
            raise ResourceConflictError(
                "The note was changed somewhere else. Reload it and try again."
            )
        return await self.get_note(actor, note_id)

    # -- items -----------------------------------------------------------------

    async def add_item(
        self, actor: AuthUser, note_id: int, request: AddItemRequest
    ) -> ItemOut:
        note = await self._editable(actor, note_id)
        data = clean_item_data(request.kind, request.data)
        await self._reopen(actor, note)
        item, _ = await self.repository.add_item(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            note_pk=note.id,
            key=str(request.key or uuid4()),
            kind=request.kind,
            data=data,
            norm=normalise(data["display"]),
        )
        return self._item(item)

    async def update_item(
        self, actor: AuthUser, note_id: int, key: UUID, request: UpdateItemRequest
    ) -> ItemOut:
        note = await self._editable(actor, note_id)
        item = await self.repository.get_item(actor.org_id, note.id, str(key))
        if item is None:
            raise NotFoundError("Item not found")
        data = norm = None
        if request.review_state is NoteItemState.suggested:
            # Undo: an AI suggestion the doctor added and then removed goes back
            # to the suggestions, as the AI first said it. Only while it is not in
            # the patient record; after that, removing it must withdraw it there.
            if (
                item.origin is not NoteItemOrigin.ai
                or item.fhir_resource_id
                or not item.ai_data
            ):
                raise BusinessRuleViolationError(
                    "Only an AI suggestion that is not in the patient record yet "
                    "can go back to being a suggestion"
                )
            data = dict(item.ai_data)
            norm = normalise(data["display"])
        elif request.data is not None:
            data = clean_item_data(item.kind, request.data)
            norm = normalise(data["display"])
        await self._reopen(actor, note)
        updated = await self.repository.update_item(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            item_pk=item.id,
            data=data,
            norm=norm,
            review_state=request.review_state,
        )
        return self._item(updated)

    # -- AI --------------------------------------------------------------------

    async def ingest_ai_run(
        self, actor: AuthUser, note_id: int, request: IngestAiRunRequest
    ) -> AiRunOut:
        """Called by the AI agent, not by the doctor: records what it returned and
        adds its items as suggestions. Nothing here touches the doctor's draft."""
        note = await self.repository.get_note(actor.org_id, note_id)
        if note is None:
            raise NotFoundError("Consultation note not found")
        return await self._record_run(actor, note, request)

    async def analyze(
        self, actor: AuthUser, note_id: int, request: AnalyzeRequest
    ) -> AiRunOut:
        """Asks the AI agents to read a stored conversation and records what they say
        as suggestions. The doctor's draft is not changed. Safe to run again: the
        new run only adds what the note does not have, dismissed things included."""
        note = await self._owned(actor, note_id)
        transcript = await self.repository.get_transcript(
            actor.org_id, note.id, request.transcript_id
        )
        if transcript is None:
            raise NotFoundError("Transcript not found")
        lines = agent_mapping.conversation_lines(transcript.turns or [])
        if not lines:
            raise BusinessRuleViolationError("The conversation is empty")
        try:
            answer = await self.agents.consultation_workflow(actor, lines)
        except AgentServiceError:
            await self._record_run(
                actor,
                note,
                IngestAiRunRequest(
                    kind=AiRunKind.soap,
                    status=AiRunStatus.failed,
                    model=WORKFLOW_MODEL,
                    transcript_id=request.transcript_id,
                    error="The AI service could not produce suggestions",
                ),
            )
            raise
        return await self._record_run(
            actor,
            note,
            IngestAiRunRequest(
                kind=AiRunKind.soap,
                model=WORKFLOW_MODEL,
                transcript_id=request.transcript_id,
                soap=agent_mapping.soap_from_agent(answer.get("soap")),
                items=[
                    IngestItem(kind=kind, data=data)
                    for kind, data in agent_mapping.items_from_agent(
                        answer.get("clinicalExtraction")
                    )
                ],
            ),
        )

    async def _record_run(
        self, actor: AuthUser, note: ConsultationNote, request: IngestAiRunRequest
    ) -> AiRunOut:
        transcript_pk = None
        if request.transcript_id is not None:
            transcript = await self.repository.get_transcript(
                actor.org_id, note.id, request.transcript_id
            )
            if transcript is None:
                raise NotFoundError("Transcript not found")
            transcript_pk = transcript.id

        items: list[tuple[NoteItemKind, dict, str]] = []
        for raw in request.items:
            try:
                data = clean_item_data(raw.kind, raw.data)
            except BusinessRuleViolationError:
                # One unusable suggestion must not lose the others.
                logger.warning(
                    "Skipped an invalid AI item",
                    extra={"event": "note.ai_item_invalid", "kind": raw.kind.value},
                )
                continue
            items.append((raw.kind, data, normalise(data["display"])))

        failed = request.status is AiRunStatus.failed
        new_status = None
        if note.status is NoteStatus.waiting_for_ai:
            new_status = NoteStatus.ai_failed if failed else NoteStatus.ai_ready

        run = await self.repository.ingest_run(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            note=note,
            kind=request.kind,
            status=request.status,
            model=request.model,
            prompt_version=request.prompt_version,
            transcript_pk=transcript_pk,
            output=None
            if failed
            else {
                "soap": request.soap.model_dump() if request.soap else None,
                "items": [{"kind": k.value, "data": d} for k, d, _ in items],
            },
            error=request.error if failed else None,
            items=items,
            new_status=new_status,
        )
        return self._run(run)

    async def list_ai_runs(self, actor: AuthUser, note_id: int) -> list[AiRunOut]:
        note = await self._owned(actor, note_id)
        return [
            self._run(r) for r in await self.repository.list_runs(actor.org_id, note.id)
        ]

    # -- transcripts -------------------------------------------------------------

    async def add_transcript(
        self, actor: AuthUser, note_id: int, request: AddTranscriptRequest
    ) -> TranscriptOut:
        note = await self._editable(actor, note_id)
        if not request.turns and not request.raw_text and not request.file_id:
            raise BusinessRuleViolationError(
                "A transcript needs its turns, its text or a file"
            )
        row = await self.repository.add_transcript(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            note_pk=note.id,
            source=request.source,
            language=request.language,
            turns=[t.model_dump(mode="json") for t in request.turns]
            if request.turns
            else None,
            raw_text=request.raw_text,
            file_id=request.file_id,
        )
        return self._transcript(row)

    async def get_transcript(
        self, actor: AuthUser, note_id: int, transcript_id: int
    ) -> TranscriptOut:
        note = await self._owned(actor, note_id)
        row = await self.repository.get_transcript(actor.org_id, note.id, transcript_id)
        if row is None:
            raise NotFoundError("Transcript not found")
        return self._transcript(row)

    # -- accept ----------------------------------------------------------------

    async def accept_note(
        self, actor: AuthUser, note_id: int, request: AcceptNoteRequest
    ) -> VersionOut:
        """Writes the note to the patient record: the confirmed items as their own
        FHIR resources, then the Composition that lists them, then the version row.

        Safe to repeat: each item and each version has an identifier on the FHIR
        side that is looked up before anything is created, and `idempotency_key`
        returns the version a first, successful call made.
        """
        note = await self._owned(actor, note_id)
        if request.idempotency_key:
            prior = await self.repository.find_version_by_key(
                actor.org_id, note.id, request.idempotency_key
            )
            if prior is not None:
                return self._version_out(prior)
        if note.status is NoteStatus.accepted:
            raise ResourceConflictError(
                f"Nothing changed since version {note.current_version_no}"
            )
        version_no = note.current_version_no + 1
        # An outpatient note that is saved again is an amendment and needs a reason. A stay goes on
        # for days, and each save only adds or stops an order: no reason is asked.
        if (
            note.appointment_id is not None
            and version_no > 1
            and not (request.change_reason or "").strip()
        ):
            raise BusinessRuleViolationError("Say why the note is being amended")

        items = await self.repository.list_items(actor.org_id, note.id)
        confirmed = [i for i in items if i.review_state is NoteItemState.confirmed]
        withdrawn = [
            i
            for i in items
            if i.review_state is NoteItemState.rejected
            and i.fhir_resource_id
            and i.fhir_closed_at is None
        ]
        soap = SoapNote.model_validate(note.draft_soap or {})
        if soap == SoapNote() and not confirmed:
            raise BusinessRuleViolationError("The note is empty")

        now = datetime.now(UTC).isoformat(timespec="seconds")
        practitioner_id = await self._practitioner_id(actor)
        encounter_id = await self._ensure_encounter(actor, note, practitioner_id, now)
        ctx = fm.Context(
            note.patient_id,
            practitioner_id,
            encounter_id,
            now,
            inpatient=note.appointment_id is None,
        )
        fhir_of = {i.key: i.fhir_resource_id for i in items if i.fhir_resource_id}

        # The records do not depend on each other, and each write is slow (the FHIR
        # server validates it), so they go together. Each has its own identifier, so a
        # retry after a failure finds what was already written.
        results = await _together(
            [self._write_item(actor, item, ctx, fhir_of) for item in confirmed]
            + [self._withdraw_item(actor, item) for item in withdrawn]
        )
        entries = [
            fm.NoteEntry(item.kind, str(fhir_id), item.data)
            for item, fhir_id in zip(confirmed, results, strict=False)
        ]

        # A stay has no SOAP note (its record is the orders and findings, each its own resource that
        # points at the stay's Encounter), so it gets no Composition. An outpatient visit does.
        composition_id = (
            None
            if note.appointment_id is None
            else await self._write_composition(
                actor,
                fm.composition(
                    soap=soap.model_dump(),
                    entries=entries,
                    ctx=ctx,
                    note_id=note.note_id,
                    version_no=version_no,
                    replaces_id=note.accepted_composition_id,
                ),
                note.note_id,
                version_no,
            )
        )
        if note.appointment_id is not None:
            # An outpatient visit ends with its note. An inpatient stay goes on: its
            # Encounter is finished at discharge, not here, and there is no appointment.
            await self._finish_encounter(actor, encounter_id, now)
            if version_no == 1:
                await self._fulfil_appointment(actor, note.appointment_id, now)

        version = await self.repository.add_version(
            tenant_id=actor.org_id,
            actor_id=actor.sub,
            note_pk=note.id,
            version_no=version_no,
            content={
                "soap": soap.model_dump(),
                "items": [
                    {
                        "key": i.key,
                        "kind": i.kind.value,
                        "data": i.data,
                        "fhir_resource_id": e.fhir_id,
                    }
                    for i, e in zip(confirmed, entries, strict=True)
                ],
            },
            composition_id=composition_id,
            replaces_composition_id=note.accepted_composition_id,
            accepted_at=datetime.fromisoformat(now),
            change_reason=(request.change_reason or None),
            idempotency_key=request.idempotency_key,
        )
        if version is None:
            raise ResourceConflictError(
                "The note was accepted somewhere else at the same time"
            )
        return self._version_out(version)

    async def list_versions(
        self, actor: AuthUser, note_id: int
    ) -> list[VersionSummary]:
        note = await self._owned(actor, note_id)
        rows = await self.repository.list_versions(actor.org_id, note.id)
        return [VersionSummary.model_validate(r, from_attributes=True) for r in rows]

    async def get_version(
        self, actor: AuthUser, note_id: int, version_no: int
    ) -> VersionOut:
        note = await self._owned(actor, note_id)
        row = await self.repository.get_version(actor.org_id, note.id, version_no)
        if row is None:
            raise NotFoundError("Version not found")
        return self._version_out(row)

    # -- helpers ---------------------------------------------------------------

    async def _owned(self, actor: AuthUser, note_id: int) -> ConsultationNote:
        note = await self.repository.get_note(actor.org_id, note_id)
        if note is None or note.owner_user_id != actor.sub:
            raise NotFoundError("Consultation note not found")
        return note

    async def _editable(self, actor: AuthUser, note_id: int) -> ConsultationNote:
        return await self._owned(actor, note_id)

    async def _reopen(self, actor: AuthUser, note: ConsultationNote) -> None:
        """Changing an accepted note makes it a draft again; the accepted version stays
        as it was, and the next accept writes a new one."""
        if note.status is NoteStatus.accepted:
            await self.repository.set_status(
                actor.org_id, note.id, actor.sub, NoteStatus.in_review
            )
            note.status = NoteStatus.in_review

    async def _out(self, note: ConsultationNote) -> NoteOut:
        items = await self.repository.list_items(note.tenant_id, note.id)
        run = await self.repository.latest_soap_run(note.tenant_id, note.id)
        transcripts = await self.repository.list_transcripts(note.tenant_id, note.id)
        ai_soap = None
        if run and run.output and run.output.get("soap"):
            try:
                ai_soap = SoapNote.model_validate(run.output["soap"])
            except ValidationError:
                ai_soap = None
        return NoteOut(
            note_id=note.note_id,
            appointment_id=note.appointment_id,
            patient_id=note.patient_id,
            encounter_id=note.encounter_id,
            status=note.status,
            version_no=note.current_version_no,
            latest_transcript_id=transcripts[-1].transcript_id if transcripts else None,
            draft=DraftOut(
                soap=SoapNote.model_validate(note.draft_soap or {}),
                version=note.draft_version,
                updated_at=note.draft_updated_at,
            ),
            items=[self._item(i) for i in items],
            ai_soap=ai_soap,
            created_at=note.created_at,
            updated_at=note.updated_at,
        )

    async def _practitioner_id(self, actor: AuthUser) -> str:
        mine = await self.fhir.search_mine(actor, "Practitioner")
        if not mine:
            raise BusinessRuleViolationError(
                "Your account is not linked to a practitioner record"
            )
        return str(mine[0]["id"])

    async def _ensure_encounter(
        self, actor: AuthUser, note: ConsultationNote, practitioner_id: str, now: str
    ) -> str:
        if note.encounter_id:
            return note.encounter_id
        if note.appointment_id is None:
            raise BusinessRuleViolationError("This note has no inpatient stay")
        encounter = await self.fhir.create(
            actor,
            fm.new_encounter(
                note.patient_id, note.appointment_id, practitioner_id, now
            ),
        )
        encounter_id = str(encounter["id"])
        await self.repository.set_encounter(
            actor.org_id, note.id, actor.sub, encounter_id
        )
        note.encounter_id = encounter_id
        return encounter_id

    async def _finish_encounter(
        self, actor: AuthUser, encounter_id: str, now: str
    ) -> None:
        encounter = await self.fhir.read(actor, "Encounter", encounter_id)
        if encounter.get("status") != "finished":
            await self.fhir.patch(
                actor,
                "Encounter",
                encounter_id,
                fm.finished_encounter_patch(encounter, now),
            )

    async def _fulfil_appointment(
        self, actor: AuthUser, appointment_id: str, now: str
    ) -> None:
        """The visit happened: the appointment is fulfilled, so it leaves the doctor's
        waiting list. Best effort: the note is already in the record, and a doctor who
        may not update appointments must still be able to accept."""
        try:
            await self.fhir.patch(
                actor,
                "Appointment",
                appointment_id,
                {"status": "fulfilled", "end": now},
            )
        except ApplicationError as exc:
            logger.warning(
                "Appointment not marked fulfilled",
                extra={"event": "note.appointment_not_fulfilled", "code": exc.code},
            )

    async def _withdraw_item(self, actor: AuthUser, item: NoteItem) -> None:
        await self.fhir.patch(
            actor,
            fm.RESOURCE_OF[item.kind],
            item.fhir_resource_id,
            fm.withdrawn_patch(item.kind),
        )
        await self.repository.close_item(actor.org_id, item.id)

    async def _write_item(
        self,
        actor: AuthUser,
        item: NoteItem,
        ctx: fm.Context,
        fhir_of: dict[str, str] | None = None,
    ) -> str:
        """Creates the item's FHIR resource, or updates it when it already exists
        (from an earlier version, or from an attempt that stopped half way)."""
        resource = fm.entry_resource(item.kind, item.key, item.data, ctx)
        # An order that takes the place of another points at it (the old one is stopped in the same save).
        prior = (fhir_of or {}).get(item.data.get("replaces", ""))
        if item.kind is NoteItemKind.medication_request and prior:
            resource["priorPrescription"] = fm.ref("MedicationRequest", prior)
        resource_type = fm.RESOURCE_OF[item.kind]
        fhir_id = item.fhir_resource_id
        if not fhir_id:
            found = await self.fhir.search(
                actor,
                resource_type,
                {"identifier": f"{fm.ITEM_IDENTIFIER_SYSTEM}|{item.key}"},
            )
            fhir_id = str(found[0]["id"]) if found else None
        if fhir_id:
            await self.fhir.patch(
                actor, resource_type, fhir_id, fm.update_body(item.kind, resource)
            )
        else:
            fhir_id = str((await self.fhir.create(actor, resource))["id"])
        if fhir_id != item.fhir_resource_id:
            await self.repository.set_item_fhir(actor.org_id, item.id, fhir_id)
            item.fhir_resource_id = fhir_id
        return fhir_id

    async def _write_composition(
        self, actor: AuthUser, resource: dict, note_id: int, version_no: int
    ) -> str:
        found = await self.fhir.search(
            actor,
            "Composition",
            {"identifier": f"{fm.VERSION_IDENTIFIER_SYSTEM}|{note_id}-v{version_no}"},
        )
        if found:
            return str(found[0]["id"])
        return str((await self.fhir.create(actor, resource))["id"])

    @staticmethod
    def _version_out(row: NoteVersion) -> VersionOut:
        return VersionOut.model_validate(row, from_attributes=True)

    @staticmethod
    def _item(item: NoteItem) -> ItemOut:
        return ItemOut(
            key=UUID(item.key),
            kind=item.kind,
            origin=item.origin,
            review_state=item.review_state,
            data=item.data,
            ai_data=item.ai_data,
            position=item.position,
            fhir_resource_id=item.fhir_resource_id,
        )

    @staticmethod
    def _run(run: NoteAiRun) -> AiRunOut:
        return AiRunOut(
            run_id=run.run_id,
            kind=run.kind,
            status=run.status,
            model=run.model,
            prompt_version=run.prompt_version,
            error=run.error,
            created_at=run.created_at,
        )

    @staticmethod
    def _transcript(row: NoteTranscript) -> TranscriptOut:
        return TranscriptOut(
            transcript_id=row.transcript_id,
            source=row.source,
            language=row.language,
            turns=row.turns,
            raw_text=row.raw_text,
            file_id=row.file_id,
            created_at=row.created_at,
        )
