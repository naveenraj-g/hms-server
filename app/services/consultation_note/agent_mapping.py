"""The AI agent's answer turned into this server's shapes.

The agent is an LLM: a field can be missing, a string where a list was meant, or
extra. Everything is read defensively and cut to the sizes the note allows, so one
odd answer cannot fail the whole run.
"""

from typing import Any

from app.models.consultation_note import NoteItemKind
from app.schemas.consultation_note import SoapNote

_LONG = 5000
_LINE = 1000
_MAX_LINES = 50


def _text(value: Any, limit: int) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        value = ", ".join(_text(v, limit) for v in value)
    return str(value).strip()[:limit]


def _lines(value: Any) -> list[str]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out = [_text(v, _LINE) for v in items]
    return [line for line in out if line][:_MAX_LINES]


def _section(raw: Any) -> dict:
    return raw if isinstance(raw, dict) else {}


def soap_from_agent(raw: Any) -> SoapNote:
    raw = raw if isinstance(raw, dict) else {}
    subjective = _section(raw.get("subjective"))
    objective = _section(raw.get("objective"))
    assessment = _section(raw.get("assessment"))
    plan = _section(raw.get("plan"))
    return SoapNote.model_validate(
        {
            "subjective": {
                "chief_complaint": _text(subjective.get("chief_complaint"), _LONG),
                "history_of_present_illness": _text(
                    subjective.get("history_of_present_illness"), _LONG
                ),
                "associated_symptoms": _lines(subjective.get("associated_symptoms")),
            },
            "objective": {"observations": _lines(objective.get("observations"))},
            "assessment": {
                "possible_conditions": _lines(assessment.get("possible_conditions")),
                "clinical_reasoning": _text(
                    assessment.get("clinical_reasoning"), _LONG
                ),
            },
            "plan": {
                "next_steps": _lines(plan.get("next_steps")),
                "when_to_seek_care": _text(plan.get("when_to_seek_care"), _LONG),
            },
            "summary": _text(raw.get("summary"), _LONG),
        }
    )


def _rows(raw: Any, key: str) -> list[dict]:
    rows = raw.get(key) if isinstance(raw, dict) else None
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _item(row: dict, fields: tuple[str, ...]) -> dict | None:
    display = _text(row.get("display"), 500)
    if not display:
        return None
    data = {"display": display}
    for field in fields:
        value = _text(row.get(field), 500)
        if value:
            data[field] = value
    return data


# agent key -> (kind, optional text fields). Codes (`terminologySystem`) are not used yet.
_EXTRACTION = {
    "conditions": (NoteItemKind.condition, ()),
    "observations": (NoteItemKind.observation, ("value", "unit")),
    "medicationRequests": (
        NoteItemKind.medication_request,
        ("dose", "frequency", "duration", "route"),
    ),
    "serviceRequests": (NoteItemKind.service_request, ()),
}


def items_from_agent(extraction: Any) -> list[tuple[NoteItemKind, dict]]:
    found: list[tuple[NoteItemKind, dict]] = []
    for key, (kind, fields) in _EXTRACTION.items():
        for row in _rows(extraction, key):
            if data := _item(row, fields):
                found.append((kind, data))
    return found


def conversation_lines(turns: list[dict]) -> list[str]:
    """`Doctor: ...` / `Patient: ...` lines, the form the agent reads."""
    lines = []
    for turn in turns:
        text = _text(turn.get("text"), 5000)
        if text:
            lines.append(f"{_text(turn.get('speaker'), 32) or 'Speaker'}: {text}")
    return lines
