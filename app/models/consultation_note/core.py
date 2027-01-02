from sqlalchemy import (
    JSON,
    BigInteger,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Sequence,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

from app.core.database import Base
from app.models.shared.tenant_audit import TenantAuditMixin

from .enums import (
    AiRunKind,
    AiRunStatus,
    NoteItemKind,
    NoteItemOrigin,
    NoteItemState,
    NoteStatus,
    TranscriptSource,
)

# JSONB on Postgres; plain JSON elsewhere (the unit tests run on SQLite).
Json = JSON().with_variant(JSONB(), "postgresql")


def _enum(cls, name: str) -> Enum:
    return Enum(cls, name=name, values_callable=lambda e: [m.value for m in e])


consultation_note_seq = Sequence(
    "consultation_note_pub_seq", start=1, increment=1, metadata=Base.metadata
)
note_ai_run_seq = Sequence(
    "note_ai_run_pub_seq", start=1, increment=1, metadata=Base.metadata
)
note_transcript_seq = Sequence(
    "note_transcript_pub_seq", start=1, increment=1, metadata=Base.metadata
)


class ConsultationNote(TenantAuditMixin, Base):
    """One consultation note per appointment, or per inpatient stay: the doctor's working draft.

    An outpatient note has an `appointment_id`. A note for an inpatient stay has none:
    its `encounter_id` is the stay's inpatient Encounter, which already exists.

    Nothing here is the medical record. The record is the FHIR Composition made by
    the accept step; this row holds the draft SOAP text and owns the items.
    """

    __tablename__ = "consultation_notes"
    __table_args__ = (
        Index(
            "uq_consultation_notes_appointment",
            "tenant_id",
            "appointment_id",
            unique=True,
        ),
        # One note per inpatient stay (a note with no appointment).
        Index(
            "uq_consultation_notes_stay",
            "tenant_id",
            "encounter_id",
            unique=True,
            postgresql_where=text("appointment_id IS NULL"),
            sqlite_where=text("appointment_id IS NULL"),
        ),
        Index("ix_consultation_notes_patient", "tenant_id", "patient_id"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    note_id = Column(
        BigInteger,
        consultation_note_seq,
        server_default=consultation_note_seq.next_value(),
        unique=True,
        index=True,
        nullable=False,
    )
    # FHIR ids, as text.
    appointment_id = Column(String, nullable=True)
    patient_id = Column(String, nullable=False)
    encounter_id = Column(String, nullable=True)
    # The doctor (IAM user id) who works on this note; nobody else can read it.
    owner_user_id = Column(String, nullable=False, index=True)
    status = Column(
        _enum(NoteStatus, "consultation_note_status"),
        nullable=False,
        default=NoteStatus.in_review,
    )

    # The doctor's SOAP draft (one document), and its optimistic-lock counter.
    draft_soap = Column(Json, nullable=True)
    draft_version = Column(Integer, nullable=False, default=0, server_default="0")
    draft_updated_by = Column(String, nullable=True)
    draft_updated_at = Column(DateTime(timezone=True), nullable=True)

    # The newest accepted version (0 = never accepted) and its FHIR Composition id.
    current_version_no = Column(Integer, nullable=False, default=0, server_default="0")
    accepted_composition_id = Column(String, nullable=True)


class NoteItem(TenantAuditMixin, Base):
    """One condition, observation, medication or order in a draft note."""

    __tablename__ = "consultation_note_items"
    __table_args__ = (
        Index("uq_note_items_key", "note_pk", "key", unique=True),
        Index("ix_note_items_norm", "note_pk", "kind", "norm"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    note_pk = Column(
        BigInteger, ForeignKey("consultation_notes.id"), nullable=False, index=True
    )
    # Stable identity across draft, versions and FHIR (a uuid, text).
    key = Column(String(36), nullable=False)
    kind = Column(_enum(NoteItemKind, "note_item_kind"), nullable=False)
    origin = Column(_enum(NoteItemOrigin, "note_item_origin"), nullable=False)
    review_state = Column(_enum(NoteItemState, "note_item_state"), nullable=False)
    ai_run_pk = Column(
        BigInteger, ForeignKey("consultation_note_ai_runs.id"), nullable=True
    )
    # The main text, lower-cased and squeezed: lets a re-run skip what was seen before.
    norm = Column(String, nullable=False)
    # What the AI first said; never changed.
    ai_data = Column(Json, nullable=True)
    data = Column(Json, nullable=False)
    position = Column(Integer, nullable=False, default=0)
    fhir_resource_id = Column(String, nullable=True)
    # Set once a rejected item that had been written to FHIR was marked
    # entered-in-error / revoked / stopped there.
    fhir_closed_at = Column(DateTime(timezone=True), nullable=True)


class NoteAiRun(TenantAuditMixin, Base):
    """What an AI agent returned, kept as it came. Never edited."""

    __tablename__ = "consultation_note_ai_runs"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(
        BigInteger,
        note_ai_run_seq,
        server_default=note_ai_run_seq.next_value(),
        unique=True,
        index=True,
        nullable=False,
    )
    note_pk = Column(
        BigInteger, ForeignKey("consultation_notes.id"), nullable=False, index=True
    )
    kind = Column(_enum(AiRunKind, "note_ai_run_kind"), nullable=False)
    status = Column(_enum(AiRunStatus, "note_ai_run_status"), nullable=False)
    model = Column(String, nullable=True)
    prompt_version = Column(String, nullable=True)
    transcript_pk = Column(
        BigInteger, ForeignKey("consultation_note_transcripts.id"), nullable=True
    )
    output = Column(Json, nullable=True)
    error = Column(Text, nullable=True)


class NoteTranscript(TenantAuditMixin, Base):
    """The conversation the AI worked from. Large and sensitive, so its own table."""

    __tablename__ = "consultation_note_transcripts"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    transcript_id = Column(
        BigInteger,
        note_transcript_seq,
        server_default=note_transcript_seq.next_value(),
        unique=True,
        index=True,
        nullable=False,
    )
    note_pk = Column(
        BigInteger, ForeignKey("consultation_notes.id"), nullable=False, index=True
    )
    source = Column(_enum(TranscriptSource, "note_transcript_source"), nullable=False)
    language = Column(String, nullable=True)
    # [{speaker, text, time}]: the conversation after diarization (who said what).
    turns = Column(Json, nullable=True)
    # What the speech-to-text heard while the microphone was on, before speakers were told apart.
    raw_text = Column(Text, nullable=True)
    # Or a FileNest file id when the audio/text was uploaded.
    file_id = Column(String, nullable=True)


class NoteVersion(TenantAuditMixin, Base):
    """One accepted state of a note. Never changed after it is written."""

    __tablename__ = "consultation_note_versions"
    __table_args__ = (
        Index("uq_note_versions_no", "note_pk", "version_no", unique=True),
        Index("ix_note_versions_idem", "note_pk", "idempotency_key"),
    )

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    note_pk = Column(
        BigInteger, ForeignKey("consultation_notes.id"), nullable=False, index=True
    )
    version_no = Column(Integer, nullable=False)
    # {soap, items: [{key, kind, data, fhir_resource_id}]} as accepted.
    content = Column(Json, nullable=False)
    # Null for the note of an inpatient stay: it has no SOAP note, so no Composition is written.
    composition_id = Column(String, nullable=True)
    replaces_composition_id = Column(String, nullable=True)
    accepted_by = Column(String, nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=False)
    change_reason = Column(Text, nullable=True)
    idempotency_key = Column(String, nullable=True)
