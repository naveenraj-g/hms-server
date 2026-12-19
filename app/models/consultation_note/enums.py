import enum


class NoteStatus(str, enum.Enum):
    """Where a consultation note is in its life.

    waiting_for_ai -> ai_ready | ai_failed, then in_review while the doctor works,
    then accepted (only after the accept step writes it to FHIR).
    """

    waiting_for_ai = "waiting_for_ai"
    ai_ready = "ai_ready"
    ai_failed = "ai_failed"
    in_review = "in_review"
    accepted = "accepted"


class NoteItemKind(str, enum.Enum):
    condition = "condition"
    observation = "observation"
    medication_request = "medication_request"
    service_request = "service_request"


class NoteItemOrigin(str, enum.Enum):
    ai = "ai"
    doctor = "doctor"


class NoteItemState(str, enum.Enum):
    """suggested: AI proposal, shown beside the note. confirmed: part of the note.
    rejected: dismissed or removed; kept so the AI is not asked again for the same thing."""

    suggested = "suggested"
    confirmed = "confirmed"
    rejected = "rejected"


class AiRunKind(str, enum.Enum):
    soap = "soap"
    extraction = "extraction"


class AiRunStatus(str, enum.Enum):
    succeeded = "succeeded"
    failed = "failed"


class TranscriptSource(str, enum.Enum):
    livekit = "livekit"
    in_person = "in_person"
    upload = "upload"
    typed = "typed"
