from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import trace_methods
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


@trace_methods
class ConsultationNoteRepository:
    """All database access for consultation notes. Every query filters by tenant."""

    def __init__(
        self, session_factory: Callable[..., AbstractAsyncContextManager[AsyncSession]]
    ):
        self.session_factory = session_factory

    # -- notes -----------------------------------------------------------------

    async def get_note(self, tenant_id: str, note_id: int) -> ConsultationNote | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(ConsultationNote).where(
                    ConsultationNote.tenant_id == tenant_id,
                    ConsultationNote.note_id == note_id,
                )
            )

    async def get_note_by_appointment(
        self, tenant_id: str, appointment_id: str
    ) -> ConsultationNote | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(ConsultationNote).where(
                    ConsultationNote.tenant_id == tenant_id,
                    ConsultationNote.appointment_id == appointment_id,
                )
            )

    async def get_note_by_stay(
        self, tenant_id: str, encounter_id: str
    ) -> ConsultationNote | None:
        """The note of an inpatient stay (a note with no appointment)."""
        async with self.session_factory() as session:
            return await session.scalar(
                select(ConsultationNote).where(
                    ConsultationNote.tenant_id == tenant_id,
                    ConsultationNote.appointment_id.is_(None),
                    ConsultationNote.encounter_id == encounter_id,
                )
            )

    async def create_note(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        appointment_id: str | None,
        patient_id: str,
        encounter_id: str | None,
        status: NoteStatus,
    ) -> tuple[ConsultationNote, bool]:
        """Returns (note, created). A second create for the same appointment (or, with no
        appointment, the same inpatient stay) returns the first one (the unique index
        decides, so two requests cannot both win)."""
        async with self.session_factory() as session:
            note = ConsultationNote(
                tenant_id=tenant_id,
                created_by=actor_id,
                owner_user_id=actor_id,
                appointment_id=appointment_id,
                patient_id=patient_id,
                encounter_id=encounter_id,
                status=status,
            )
            session.add(note)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                same = (
                    ConsultationNote.appointment_id == appointment_id
                    if appointment_id is not None
                    else (
                        ConsultationNote.appointment_id.is_(None)
                        & (ConsultationNote.encounter_id == encounter_id)
                    )
                )
                existing = await session.scalar(
                    select(ConsultationNote).where(
                        ConsultationNote.tenant_id == tenant_id, same
                    )
                )
                if existing is None:
                    raise
                return existing, False
            await session.refresh(note)
            return note, True

    async def save_draft(
        self,
        *,
        tenant_id: str,
        note_pk: int,
        actor_id: str,
        soap: dict[str, Any],
        expected_version: int,
    ) -> int | None:
        """Writes the draft if nobody changed it since `expected_version`.
        Returns the new version, or None when the version no longer matches."""
        async with self.session_factory() as session:
            result = await session.execute(
                update(ConsultationNote)
                .where(
                    ConsultationNote.id == note_pk,
                    ConsultationNote.tenant_id == tenant_id,
                    ConsultationNote.draft_version == expected_version,
                )
                .values(
                    draft_soap=soap,
                    draft_version=expected_version + 1,
                    draft_updated_by=actor_id,
                    draft_updated_at=datetime.now(UTC),
                    updated_by=actor_id,
                    updated_at=datetime.now(UTC),
                )
            )
            await session.commit()
            return expected_version + 1 if result.rowcount else None

    async def set_status(
        self, tenant_id: str, note_pk: int, actor_id: str, status: NoteStatus
    ) -> None:
        async with self.session_factory() as session:
            await session.execute(
                update(ConsultationNote)
                .where(
                    ConsultationNote.id == note_pk,
                    ConsultationNote.tenant_id == tenant_id,
                )
                .values(status=status, updated_by=actor_id)
            )
            await session.commit()

    # -- items -----------------------------------------------------------------

    async def list_items(self, tenant_id: str, note_pk: int) -> list[NoteItem]:
        async with self.session_factory() as session:
            rows = await session.scalars(
                select(NoteItem)
                .where(NoteItem.tenant_id == tenant_id, NoteItem.note_pk == note_pk)
                .order_by(NoteItem.position, NoteItem.id)
            )
            return list(rows)

    async def get_item(self, tenant_id: str, note_pk: int, key: str) -> NoteItem | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(NoteItem).where(
                    NoteItem.tenant_id == tenant_id,
                    NoteItem.note_pk == note_pk,
                    NoteItem.key == key,
                )
            )

    async def add_item(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        note_pk: int,
        key: str,
        kind: NoteItemKind,
        data: dict[str, Any],
        norm: str,
    ) -> tuple[NoteItem, bool]:
        """A doctor-added item, confirmed at once. A repeat of the same `key` returns
        the item that is already there (so a retried request is safe)."""
        async with self.session_factory() as session:
            item = NoteItem(
                tenant_id=tenant_id,
                created_by=actor_id,
                note_pk=note_pk,
                key=key,
                kind=kind,
                origin=NoteItemOrigin.doctor,
                review_state=NoteItemState.confirmed,
                norm=norm,
                data=data,
                position=await self._next_position(session, note_pk),
            )
            session.add(item)
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                existing = await session.scalar(
                    select(NoteItem).where(
                        NoteItem.tenant_id == tenant_id,
                        NoteItem.note_pk == note_pk,
                        NoteItem.key == key,
                    )
                )
                if existing is None:
                    raise
                return existing, False
            await session.refresh(item)
            return item, True

    async def update_item(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        item_pk: int,
        data: dict[str, Any] | None,
        norm: str | None,
        review_state: NoteItemState | None,
    ) -> NoteItem | None:
        values: dict[str, Any] = {
            "updated_by": actor_id,
            "updated_at": datetime.now(UTC),
        }
        if data is not None:
            values["data"] = data
            values["norm"] = norm
        if review_state is not None:
            values["review_state"] = review_state
        async with self.session_factory() as session:
            await session.execute(
                update(NoteItem)
                .where(NoteItem.id == item_pk, NoteItem.tenant_id == tenant_id)
                .values(**values)
            )
            await session.commit()
            return await session.scalar(
                select(NoteItem).where(
                    NoteItem.id == item_pk, NoteItem.tenant_id == tenant_id
                )
            )

    # -- AI runs and transcripts -------------------------------------------------

    async def ingest_run(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        note: ConsultationNote,
        kind: AiRunKind,
        status: AiRunStatus,
        model: str | None,
        prompt_version: str | None,
        transcript_pk: int | None,
        output: dict[str, Any] | None,
        error: str | None,
        items: list[tuple[NoteItemKind, dict[str, Any], str]],
        new_status: NoteStatus | None,
    ) -> NoteAiRun:
        """The run, its suggested items and the note's new status, in ONE transaction.
        Items whose (kind, text) the note already has, in any state, are skipped."""
        async with self.session_factory() as session:
            run = NoteAiRun(
                tenant_id=tenant_id,
                created_by=actor_id,
                note_pk=note.id,
                kind=kind,
                status=status,
                model=model,
                prompt_version=prompt_version,
                transcript_pk=transcript_pk,
                output=output,
                error=error,
            )
            session.add(run)
            await session.flush()

            seen = {
                (row.kind, row.norm)
                for row in await session.scalars(
                    select(NoteItem).where(
                        NoteItem.tenant_id == tenant_id, NoteItem.note_pk == note.id
                    )
                )
            }
            position = await self._next_position(session, note.id)
            for item_kind, data, norm in items:
                if (item_kind, norm) in seen:
                    continue
                seen.add((item_kind, norm))
                session.add(
                    NoteItem(
                        tenant_id=tenant_id,
                        created_by=actor_id,
                        note_pk=note.id,
                        key=str(uuid4()),
                        kind=item_kind,
                        origin=NoteItemOrigin.ai,
                        review_state=NoteItemState.suggested,
                        ai_run_pk=run.id,
                        norm=norm,
                        ai_data=data,
                        data=data,
                        position=position,
                    )
                )
                position += 1

            if new_status is not None:
                await session.execute(
                    update(ConsultationNote)
                    .where(
                        ConsultationNote.id == note.id,
                        ConsultationNote.tenant_id == tenant_id,
                    )
                    .values(status=new_status, updated_by=actor_id)
                )
            await session.commit()
            await session.refresh(run)
            return run

    async def latest_soap_run(self, tenant_id: str, note_pk: int) -> NoteAiRun | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(NoteAiRun)
                .where(
                    NoteAiRun.tenant_id == tenant_id,
                    NoteAiRun.note_pk == note_pk,
                    NoteAiRun.kind == AiRunKind.soap,
                    NoteAiRun.status == AiRunStatus.succeeded,
                )
                .order_by(NoteAiRun.id.desc())
                .limit(1)
            )

    async def list_runs(self, tenant_id: str, note_pk: int) -> list[NoteAiRun]:
        async with self.session_factory() as session:
            rows = await session.scalars(
                select(NoteAiRun)
                .where(NoteAiRun.tenant_id == tenant_id, NoteAiRun.note_pk == note_pk)
                .order_by(NoteAiRun.id)
            )
            return list(rows)

    async def add_transcript(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        note_pk: int,
        source,
        language: str | None,
        turns: list[dict[str, Any]] | None,
        raw_text: str | None,
        file_id: str | None,
    ) -> NoteTranscript:
        async with self.session_factory() as session:
            row = NoteTranscript(
                tenant_id=tenant_id,
                created_by=actor_id,
                note_pk=note_pk,
                source=source,
                language=language,
                turns=turns,
                raw_text=raw_text,
                file_id=file_id,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return row

    async def get_transcript(
        self, tenant_id: str, note_pk: int, transcript_id: int
    ) -> NoteTranscript | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(NoteTranscript).where(
                    NoteTranscript.tenant_id == tenant_id,
                    NoteTranscript.note_pk == note_pk,
                    NoteTranscript.transcript_id == transcript_id,
                )
            )

    async def list_transcripts(
        self, tenant_id: str, note_pk: int
    ) -> list[NoteTranscript]:
        async with self.session_factory() as session:
            rows = await session.scalars(
                select(NoteTranscript)
                .where(
                    NoteTranscript.tenant_id == tenant_id,
                    NoteTranscript.note_pk == note_pk,
                )
                .order_by(NoteTranscript.id)
            )
            return list(rows)

    # -- accept ----------------------------------------------------------------

    async def set_encounter(
        self, tenant_id: str, note_pk: int, actor_id: str, encounter_id: str
    ) -> None:
        async with self.session_factory() as session:
            await session.execute(
                update(ConsultationNote)
                .where(
                    ConsultationNote.id == note_pk,
                    ConsultationNote.tenant_id == tenant_id,
                )
                .values(encounter_id=encounter_id, updated_by=actor_id)
            )
            await session.commit()

    async def set_item_fhir(
        self, tenant_id: str, item_pk: int, fhir_resource_id: str
    ) -> None:
        async with self.session_factory() as session:
            await session.execute(
                update(NoteItem)
                .where(NoteItem.id == item_pk, NoteItem.tenant_id == tenant_id)
                .values(fhir_resource_id=fhir_resource_id)
            )
            await session.commit()

    async def close_item(self, tenant_id: str, item_pk: int) -> None:
        async with self.session_factory() as session:
            await session.execute(
                update(NoteItem)
                .where(NoteItem.id == item_pk, NoteItem.tenant_id == tenant_id)
                .values(fhir_closed_at=datetime.now(UTC))
            )
            await session.commit()

    async def add_version(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        note_pk: int,
        version_no: int,
        content: dict[str, Any],
        composition_id: str | None,
        replaces_composition_id: str | None,
        accepted_at: datetime,
        change_reason: str | None,
        idempotency_key: str | None,
    ) -> NoteVersion | None:
        """The version row and the note's new status in one transaction. None when
        another request already wrote this version number."""
        async with self.session_factory() as session:
            version = NoteVersion(
                tenant_id=tenant_id,
                created_by=actor_id,
                note_pk=note_pk,
                version_no=version_no,
                content=content,
                composition_id=composition_id,
                replaces_composition_id=replaces_composition_id,
                accepted_by=actor_id,
                accepted_at=accepted_at,
                change_reason=change_reason,
                idempotency_key=idempotency_key,
            )
            session.add(version)
            await session.execute(
                update(ConsultationNote)
                .where(
                    ConsultationNote.id == note_pk,
                    ConsultationNote.tenant_id == tenant_id,
                )
                .values(
                    status=NoteStatus.accepted,
                    current_version_no=version_no,
                    accepted_composition_id=composition_id,
                    updated_by=actor_id,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()
                return None
            await session.refresh(version)
            return version

    async def find_version_by_key(
        self, tenant_id: str, note_pk: int, idempotency_key: str
    ) -> NoteVersion | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(NoteVersion).where(
                    NoteVersion.tenant_id == tenant_id,
                    NoteVersion.note_pk == note_pk,
                    NoteVersion.idempotency_key == idempotency_key,
                )
            )

    async def list_versions(self, tenant_id: str, note_pk: int) -> list[NoteVersion]:
        async with self.session_factory() as session:
            rows = await session.scalars(
                select(NoteVersion)
                .where(
                    NoteVersion.tenant_id == tenant_id, NoteVersion.note_pk == note_pk
                )
                .order_by(NoteVersion.version_no)
            )
            return list(rows)

    async def get_version(
        self, tenant_id: str, note_pk: int, version_no: int
    ) -> NoteVersion | None:
        async with self.session_factory() as session:
            return await session.scalar(
                select(NoteVersion).where(
                    NoteVersion.tenant_id == tenant_id,
                    NoteVersion.note_pk == note_pk,
                    NoteVersion.version_no == version_no,
                )
            )

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    async def _next_position(session: AsyncSession, note_pk: int) -> int:
        top = await session.scalar(
            select(func.max(NoteItem.position)).where(NoteItem.note_pk == note_pk)
        )
        return 0 if top is None else top + 1
