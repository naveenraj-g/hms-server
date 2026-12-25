"""A consultation note as FHIR R4: the entry resources and the Composition.

Pure functions, no I/O. Everything is plain text (`code.text`) for now: when value
sets arrive, a `coding` is added next to the text here and nowhere else.
"""

import re
from dataclasses import dataclass
from html import escape

from app.models.consultation_note import NoteItemKind

ITEM_IDENTIFIER_SYSTEM = "urn:hms:consultation-note-item"
VERSION_IDENTIFIER_SYSTEM = "urn:hms:consultation-note-version"

_HL7 = "http://terminology.hl7.org/CodeSystem"
_CLINICAL = {"active", "recurrence", "relapse", "inactive", "remission", "resolved"}
_VERIFICATION = {"unconfirmed", "provisional", "differential", "confirmed", "refuted"}
_OBS_STATUS = {"registered", "preliminary", "final", "amended", "corrected"}
_MED_STATUS = {"active", "on-hold", "completed", "draft"}
_SR_STATUS = {"draft", "active", "on-hold", "completed"}
_INTENT = {
    "proposal",
    "plan",
    "directive",
    "order",
    "original-order",
    "reflex-order",
    "filler-order",
    "instance-order",
    "option",
}
_PRIORITY = {"routine", "urgent", "asap", "stat"}
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")

# The section each kind is listed under in the Composition.
SECTION_OF = {
    NoteItemKind.observation: "Objective",
    NoteItemKind.condition: "Assessment",
    NoteItemKind.service_request: "Plan",
    NoteItemKind.medication_request: "Plan",
}
RESOURCE_OF = {
    NoteItemKind.condition: "Condition",
    NoteItemKind.observation: "Observation",
    NoteItemKind.medication_request: "MedicationRequest",
    NoteItemKind.service_request: "ServiceRequest",
}


@dataclass(frozen=True)
class Context:
    patient_id: str
    practitioner_id: str
    encounter_id: str
    now: str  # ISO 8601 with offset


def ref(resource_type: str, resource_id: str) -> dict:
    return {"reference": f"{resource_type}/{resource_id}"}


def _code(value: str | None, allowed: set[str], default: str | None) -> str | None:
    """A free-text status turned into a FHIR code, or the default when it is not one."""
    if value:
        candidate = value.strip().lower().replace(" ", "-")
        if candidate in allowed:
            return candidate
    return default


def _concept(system: str, code: str) -> dict:
    return {"coding": [{"system": system, "code": code}]}


def _notes(data: dict) -> list[dict] | None:
    return [{"text": data["note"]}] if data.get("note") else None


def _compact(resource: dict) -> dict:
    return {k: v for k, v in resource.items() if v not in (None, "", [], {})}


def _identifier(key: str) -> list[dict]:
    return [{"system": ITEM_IDENTIFIER_SYSTEM, "value": key}]


# -- entry resources -------------------------------------------------------------


def condition(key: str, data: dict, ctx: Context) -> dict:
    return _compact(
        {
            "resourceType": "Condition",
            "identifier": _identifier(key),
            "clinicalStatus": _concept(
                f"{_HL7}/condition-clinical",
                _code(data.get("clinical_status"), _CLINICAL, "active"),
            ),
            "verificationStatus": _concept(
                f"{_HL7}/condition-ver-status",
                _code(data.get("verification_status"), _VERIFICATION, "confirmed"),
            ),
            "category": [_concept(f"{_HL7}/condition-category", "encounter-diagnosis")],
            "severity": {"text": data["severity"]} if data.get("severity") else None,
            "code": {"text": data["display"]},
            "subject": ref("Patient", ctx.patient_id),
            "encounter": ref("Encounter", ctx.encounter_id),
            "onsetString": data.get("onset"),
            "recordedDate": ctx.now,
            "recorder": ref("Practitioner", ctx.practitioner_id),
            "note": _notes(data),
        }
    )


def observation(key: str, data: dict, ctx: Context) -> dict:
    value = data.get("value")
    quantity = None
    text = None
    if value and _NUMBER.match(value.strip()):
        quantity = _compact({"value": float(value), "unit": data.get("unit")})
    elif value:
        text = f"{value} {data['unit']}" if data.get("unit") else value
    return _compact(
        {
            "resourceType": "Observation",
            "identifier": _identifier(key),
            "status": _code(data.get("status"), _OBS_STATUS, "final"),
            "category": [_concept(f"{_HL7}/observation-category", "exam")],
            "code": {"text": data["display"]},
            "subject": ref("Patient", ctx.patient_id),
            "encounter": ref("Encounter", ctx.encounter_id),
            "effectiveDateTime": ctx.now,
            "performer": [ref("Practitioner", ctx.practitioner_id)],
            "valueQuantity": quantity,
            "valueString": text,
            "interpretation": (
                [{"text": data["interpretation"]}]
                if data.get("interpretation")
                else None
            ),
            "note": _notes(data),
        }
    )


def dosage_text(data: dict) -> str:
    duration = f"for {data['duration']}" if data.get("duration") else None
    return " ".join(
        p
        for p in (data.get("dose"), data.get("route"), data.get("frequency"), duration)
        if p
    )


def _med_code(data: dict) -> dict:
    """What is prescribed: the picked code (RxNorm or SNOMED CT, with that system's own name as the coding's display) and the
    clinic's name as text; the text alone when the doctor typed the medicine."""
    text, code, system = data["display"], data.get("display_code"), data.get("display_system")
    if code and system:
        coding: dict = {"system": system, "code": code}
        if data.get("display_official"):
            coding["display"] = data["display_official"]
        return {"coding": [coding], "text": text}
    return {"text": text}


def medication_request(key: str, data: dict, ctx: Context) -> dict:
    dosage = _compact(
        {
            "text": dosage_text(data),
            "route": {"text": data["route"]} if data.get("route") else None,
            "patientInstruction": data.get("patient_instruction"),
        }
    )
    return _compact(
        {
            "resourceType": "MedicationRequest",
            "identifier": _identifier(key),
            "status": _code(data.get("status"), _MED_STATUS, "active"),
            "intent": _code(data.get("intent"), _INTENT, "order"),
            "priority": _code(data.get("priority"), _PRIORITY, None),
            "medicationCodeableConcept": _med_code(data),
            "subject": ref("Patient", ctx.patient_id),
            "encounter": ref("Encounter", ctx.encounter_id),
            "authoredOn": ctx.now,
            "requester": ref("Practitioner", ctx.practitioner_id),
            "reasonCode": [{"text": data["reason"]}] if data.get("reason") else None,
            "dosageInstruction": [dosage] if dosage else None,
            "note": _notes(data),
        }
    )


_SNOMED = "http://snomed.info/sct"
_LOINC = "http://loinc.org"


def _sr_category(data: dict) -> list[dict] | None:
    """The order's category: the picked SNOMED code with its name, else the text alone."""
    text, code = data.get("category"), data.get("category_code")
    if code:
        concept: dict = {"coding": [{"system": _SNOMED, "code": code}]}
        if text:
            concept["coding"][0]["display"] = text
            concept["text"] = text
        return [concept]
    return [{"text": text}] if text else None


def _sr_code(data: dict) -> dict:
    """What is ordered: the picked LOINC code (with LOINC's own name as the coding's display) and the everyday name as text."""
    text, code = data["display"], data.get("display_code")
    if code:
        coding: dict = {"system": _LOINC, "code": code}
        if data.get("display_official"):
            coding["display"] = data["display_official"]
        return {"coding": [coding], "text": text}
    return {"text": text}


def service_request(key: str, data: dict, ctx: Context) -> dict:
    return _compact(
        {
            "resourceType": "ServiceRequest",
            "identifier": _identifier(key),
            "status": _code(data.get("status"), _SR_STATUS, "active"),
            "intent": _code(data.get("intent"), _INTENT, "order"),
            "priority": _code(data.get("priority"), _PRIORITY, None),
            "category": _sr_category(data),
            "code": _sr_code(data),
            "subject": ref("Patient", ctx.patient_id),
            "encounter": ref("Encounter", ctx.encounter_id),
            "authoredOn": ctx.now,
            "requester": ref("Practitioner", ctx.practitioner_id),
            "reasonCode": [{"text": data["reason"]}] if data.get("reason") else None,
            "patientInstruction": data.get("patient_instruction"),
            "note": _notes(data),
        }
    )


_BUILDERS = {
    NoteItemKind.condition: condition,
    NoteItemKind.observation: observation,
    NoteItemKind.medication_request: medication_request,
    NoteItemKind.service_request: service_request,
}


def entry_resource(kind: NoteItemKind, key: str, data: dict, ctx: Context) -> dict:
    return _BUILDERS[kind](key, data, ctx)


# Elements the doctor can clear. A merge-patch leaves an element alone unless it is
# sent, so an update sends `null` for every one of these that is now empty.
_CLEARABLE = {
    NoteItemKind.condition: ("severity", "onsetString", "note"),
    NoteItemKind.observation: (
        "valueQuantity",
        "valueString",
        "interpretation",
        "note",
    ),
    NoteItemKind.medication_request: (
        "priority",
        "reasonCode",
        "dosageInstruction",
        "note",
    ),
    NoteItemKind.service_request: (
        "priority",
        "category",
        "reasonCode",
        "patientInstruction",
        "note",
    ),
}
# Set once when the record is first written; an amendment must not move them.
_FIXED = (
    "identifier",
    "recordedDate",
    "authoredOn",
    "effectiveDateTime",
    "recorder",
    "requester",
    "performer",
    "subject",
    "encounter",
)


def update_body(kind: NoteItemKind, resource: dict) -> dict:
    """The merge-patch that makes an existing record match the item again."""
    body = {k: v for k, v in resource.items() if k not in _FIXED}
    if kind in (NoteItemKind.condition, NoteItemKind.observation):
        body.pop("category", None)
    for name in _CLEARABLE[kind]:
        body.setdefault(name, None)
    return body


def withdrawn_patch(kind: NoteItemKind) -> dict:
    """What a record becomes when the doctor takes the item out of the note.
    Nothing in the patient record is deleted."""
    if kind is NoteItemKind.condition:
        return {
            "verificationStatus": _concept(
                f"{_HL7}/condition-ver-status", "entered-in-error"
            )
        }
    if kind is NoteItemKind.observation:
        return {"status": "entered-in-error"}
    if kind is NoteItemKind.service_request:
        return {"status": "revoked"}
    return {"status": "stopped"}


# -- encounter -------------------------------------------------------------------


def new_encounter(
    patient_id: str, appointment_id: str, practitioner_id: str, now: str
) -> dict:
    return {
        "resourceType": "Encounter",
        "status": "in-progress",
        "class": {
            "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
            "code": "AMB",
            "display": "ambulatory",
        },
        "subject": ref("Patient", patient_id),
        "appointment": [ref("Appointment", appointment_id)],
        "participant": [{"individual": ref("Practitioner", practitioner_id)}],
        "period": {"start": now},
    }


def finished_encounter_patch(encounter: dict, now: str) -> dict:
    start = (encounter.get("period") or {}).get("start") or now
    return {"status": "finished", "period": {"start": start, "end": now}}


# -- composition -----------------------------------------------------------------


def item_line(kind: NoteItemKind, data: dict) -> str:
    """One readable line for the section's narrative."""
    if kind is NoteItemKind.observation:
        value = " ".join(p for p in (data.get("value"), data.get("unit")) if p)
        return f"{data['display']}: {value}" if value else data["display"]
    if kind is NoteItemKind.medication_request:
        return " - ".join(p for p in (data["display"], dosage_text(data)) if p)
    if kind is NoteItemKind.condition and data.get("severity"):
        return f"{data['display']} ({data['severity']})"
    return data["display"]


def _narrative(*blocks: tuple[str, str | list[str]]) -> dict:
    parts: list[str] = []
    for tag, content in blocks:
        if tag == "p" and content:
            parts.append(f"<p>{escape(str(content))}</p>")
        elif tag == "ul" and content:
            lines = "".join(f"<li>{escape(line)}</li>" for line in content)
            parts.append(f"<ul>{lines}</ul>")
    body = "".join(parts) or "<p>Not recorded.</p>"
    return {
        "status": "additional",
        "div": f'<div xmlns="http://www.w3.org/1999/xhtml">{body}</div>',
    }


def _titled(title: str, text: str | list[str]) -> dict:
    block = ("ul", text) if isinstance(text, list) else ("p", text)
    return {"title": title, "text": _narrative(block)}


@dataclass(frozen=True)
class NoteEntry:
    kind: NoteItemKind
    fhir_id: str
    data: dict


def composition(
    *,
    soap: dict,
    entries: list[NoteEntry],
    ctx: Context,
    note_id: int,
    version_no: int,
    replaces_id: str | None,
) -> dict:
    subjective = soap.get("subjective", {})
    objective = soap.get("objective", {})
    assessment = soap.get("assessment", {})
    plan = soap.get("plan", {})

    def of(section: str) -> list[NoteEntry]:
        return [e for e in entries if SECTION_OF[e.kind] == section]

    def refs(section: str) -> list[dict]:
        return [ref(RESOURCE_OF[e.kind], e.fhir_id) for e in of(section)]

    def lines(section: str) -> list[str]:
        return [item_line(e.kind, e.data) for e in of(section)]

    sections = [
        {"title": "Summary", "text": _narrative(("p", soap.get("summary", "")))},
        {
            "title": "Subjective",
            "text": _narrative(
                ("p", subjective.get("chief_complaint", "")),
                ("p", subjective.get("history_of_present_illness", "")),
                ("ul", subjective.get("associated_symptoms", [])),
            ),
            "section": [
                _titled("Chief complaint", subjective.get("chief_complaint", "")),
                _titled(
                    "History of present illness",
                    subjective.get("history_of_present_illness", ""),
                ),
                _titled(
                    "Associated symptoms", subjective.get("associated_symptoms", [])
                ),
            ],
        },
        {
            "title": "Objective",
            "text": _narrative(
                ("ul", objective.get("observations", [])), ("ul", lines("Objective"))
            ),
            "entry": refs("Objective"),
        },
        {
            "title": "Assessment",
            "text": _narrative(
                ("p", assessment.get("clinical_reasoning", "")),
                ("ul", assessment.get("possible_conditions", [])),
                ("ul", lines("Assessment")),
            ),
            "entry": refs("Assessment"),
        },
        {
            "title": "Plan",
            "text": _narrative(
                ("ul", plan.get("next_steps", [])),
                ("ul", lines("Plan")),
                ("p", plan.get("when_to_seek_care", "")),
            ),
            "entry": refs("Plan"),
        },
    ]
    return _compact(
        {
            "resourceType": "Composition",
            "identifier": {
                "system": VERSION_IDENTIFIER_SYSTEM,
                "value": f"{note_id}-v{version_no}",
            },
            "status": "final" if version_no == 1 else "amended",
            "type": {"text": "Consultation note"},
            "subject": ref("Patient", ctx.patient_id),
            "encounter": ref("Encounter", ctx.encounter_id),
            "date": ctx.now,
            "author": [ref("Practitioner", ctx.practitioner_id)],
            "title": "Consultation note",
            "attester": [
                {
                    "mode": "professional",
                    "time": ctx.now,
                    "party": ref("Practitioner", ctx.practitioner_id),
                }
            ],
            "relatesTo": (
                [
                    {
                        "code": "replaces",
                        "targetReference": ref("Composition", replaces_id),
                    }
                ]
                if replaces_id
                else None
            ),
            "section": [_compact(s) for s in sections],
        }
    )
