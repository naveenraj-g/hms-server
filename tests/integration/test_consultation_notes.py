"""Consultation notes through the HTTP API, with an in-memory repository.

The repository's own SQL is checked against Postgres by hand (the tables use
sequences, which SQLite does not have); everything the service decides is here.
"""

from datetime import UTC, datetime
from itertools import count
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dependency_injector import providers

from app.auth import dependencies
from app.di.container import container
from app.errors.infrastructure import AgentServiceError, FhirServerError
from app.models.consultation_note import (
    NoteItemOrigin,
    NoteItemState,
    NoteStatus,
)

AUTH = {"Authorization": "Bearer t"}
BASE = "/api/v1/consultation-notes"
DOCTOR = {
    "sub": "doc1",
    "activeOrganizationId": "org1",
    "permissions": [
        "consultation_note:create",
        "consultation_note:read",
        "consultation_note:update",
        "consultation_note:accept",
    ],
}
AGENT = {
    "sub": "agent",
    "activeOrganizationId": "org1",
    "permissions": ["consultation_note:ingest"],
}


class FakeRepository:
    """Same behaviour as ConsultationNoteRepository, kept in lists."""

    def __init__(self):
        self.notes, self.items, self.runs, self.transcripts = [], [], [], []
        self.versions = []
        self._pk = count(1)

    def _now(self):
        return datetime.now(UTC)

    async def get_note(self, tenant_id, note_id):
        return next(
            (
                n
                for n in self.notes
                if n.tenant_id == tenant_id and n.note_id == note_id
            ),
            None,
        )

    async def get_note_by_appointment(self, tenant_id, appointment_id):
        return next(
            (
                n
                for n in self.notes
                if n.tenant_id == tenant_id and n.appointment_id == appointment_id
            ),
            None,
        )

    async def get_note_by_stay(self, tenant_id, encounter_id):
        return next(
            (
                n
                for n in self.notes
                if n.tenant_id == tenant_id
                and n.appointment_id is None
                and n.encounter_id == encounter_id
            ),
            None,
        )

    async def create_note(
        self, *, tenant_id, actor_id, appointment_id, patient_id, encounter_id, status
    ):
        existing = (
            await self.get_note_by_appointment(tenant_id, appointment_id)
            if appointment_id is not None
            else await self.get_note_by_stay(tenant_id, encounter_id)
        )
        if existing:
            return existing, False
        pk = next(self._pk)
        note = SimpleNamespace(
            id=pk,
            note_id=100 + pk,
            tenant_id=tenant_id,
            owner_user_id=actor_id,
            appointment_id=appointment_id,
            patient_id=patient_id,
            encounter_id=encounter_id,
            status=status,
            draft_soap=None,
            draft_version=0,
            draft_updated_at=None,
            current_version_no=0,
            accepted_composition_id=None,
            created_at=self._now(),
            updated_at=None,
        )
        self.notes.append(note)
        return note, True

    async def save_draft(self, *, tenant_id, note_pk, actor_id, soap, expected_version):
        note = next(n for n in self.notes if n.id == note_pk)
        if note.draft_version != expected_version:
            return None
        note.draft_soap = soap
        note.draft_version += 1
        return note.draft_version

    async def set_status(self, tenant_id, note_pk, actor_id, status):
        next(n for n in self.notes if n.id == note_pk).status = status

    async def list_items(self, tenant_id, note_pk):
        return sorted(
            (i for i in self.items if i.note_pk == note_pk), key=lambda i: i.position
        )

    async def get_item(self, tenant_id, note_pk, key):
        return next(
            (i for i in self.items if i.note_pk == note_pk and i.key == key), None
        )

    def _new_item(self, note_pk, key, kind, origin, state, data, norm, ai_data=None):
        item = SimpleNamespace(
            id=next(self._pk),
            note_pk=note_pk,
            key=key,
            kind=kind,
            origin=origin,
            review_state=state,
            norm=norm,
            data=data,
            ai_data=ai_data,
            position=len([i for i in self.items if i.note_pk == note_pk]),
            fhir_resource_id=None,
            fhir_closed_at=None,
        )
        self.items.append(item)
        return item

    async def add_item(self, *, tenant_id, actor_id, note_pk, key, kind, data, norm):
        if existing := await self.get_item(tenant_id, note_pk, key):
            return existing, False
        return (
            self._new_item(
                note_pk,
                key,
                kind,
                NoteItemOrigin.doctor,
                NoteItemState.confirmed,
                data,
                norm,
            ),
            True,
        )

    async def update_item(
        self, *, tenant_id, actor_id, item_pk, data, norm, review_state
    ):
        item = next(i for i in self.items if i.id == item_pk)
        if data is not None:
            item.data, item.norm = data, norm
        if review_state is not None:
            item.review_state = review_state
        return item

    async def ingest_run(
        self,
        *,
        tenant_id,
        actor_id,
        note,
        kind,
        status,
        model,
        prompt_version,
        transcript_pk,
        output,
        error,
        items,
        new_status,
    ):
        run = SimpleNamespace(
            id=next(self._pk),
            run_id=500 + len(self.runs),
            note_pk=note.id,
            kind=kind,
            status=status,
            model=model,
            prompt_version=prompt_version,
            output=output,
            error=error,
            created_at=self._now(),
        )
        self.runs.append(run)
        seen = {(i.kind, i.norm) for i in self.items if i.note_pk == note.id}
        for item_kind, data, norm in items:
            if (item_kind, norm) in seen:
                continue
            seen.add((item_kind, norm))
            self._new_item(
                note.id,
                str(uuid4()),
                item_kind,
                NoteItemOrigin.ai,
                NoteItemState.suggested,
                data,
                norm,
                ai_data=data,
            )
        if new_status is not None:
            note.status = new_status
        return run

    async def latest_soap_run(self, tenant_id, note_pk):
        runs = [
            r
            for r in self.runs
            if r.note_pk == note_pk
            and r.kind.value == "soap"
            and r.status.value == "succeeded"
        ]
        return runs[-1] if runs else None

    async def list_runs(self, tenant_id, note_pk):
        return [r for r in self.runs if r.note_pk == note_pk]

    async def add_transcript(
        self,
        *,
        tenant_id,
        actor_id,
        note_pk,
        source,
        language,
        turns,
        raw_text,
        file_id,
    ):
        row = SimpleNamespace(
            id=next(self._pk),
            transcript_id=900 + len(self.transcripts),
            note_pk=note_pk,
            source=source,
            language=language,
            turns=turns,
            raw_text=raw_text,
            file_id=file_id,
            created_at=self._now(),
        )
        self.transcripts.append(row)
        return row

    async def set_encounter(self, tenant_id, note_pk, actor_id, encounter_id):
        next(n for n in self.notes if n.id == note_pk).encounter_id = encounter_id

    async def set_item_fhir(self, tenant_id, item_pk, fhir_resource_id):
        next(
            i for i in self.items if i.id == item_pk
        ).fhir_resource_id = fhir_resource_id

    async def close_item(self, tenant_id, item_pk):
        next(i for i in self.items if i.id == item_pk).fhir_closed_at = self._now()

    async def add_version(
        self,
        *,
        tenant_id,
        actor_id,
        note_pk,
        version_no,
        content,
        composition_id,
        replaces_composition_id,
        accepted_at,
        change_reason,
        idempotency_key,
    ):
        note = next(n for n in self.notes if n.id == note_pk)
        version = SimpleNamespace(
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
        self.versions.append(version)
        note.status = NoteStatus.accepted
        note.current_version_no = version_no
        note.accepted_composition_id = composition_id
        return version

    async def find_version_by_key(self, tenant_id, note_pk, idempotency_key):
        return next(
            (
                v
                for v in self.versions
                if v.note_pk == note_pk and v.idempotency_key == idempotency_key
            ),
            None,
        )

    async def list_versions(self, tenant_id, note_pk):
        return [v for v in self.versions if v.note_pk == note_pk]

    async def get_version(self, tenant_id, note_pk, version_no):
        return next(
            (
                v
                for v in self.versions
                if v.note_pk == note_pk and v.version_no == version_no
            ),
            None,
        )

    async def list_transcripts(self, tenant_id, note_pk):
        return [t for t in self.transcripts if t.note_pk == note_pk]

    async def get_transcript(self, tenant_id, note_pk, transcript_id):
        return next(
            (
                t
                for t in self.transcripts
                if t.note_pk == note_pk and t.transcript_id == transcript_id
            ),
            None,
        )


class FakeFhir:
    """Stands in for fhir-server: stores what it is given and answers searches."""

    def __init__(self):
        self.resources: dict[tuple[str, str], dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.practitioners = [{"resourceType": "Practitioner", "id": "7"}]
        self.fail_on: str | None = None
        self._ids = count(1)

    async def create(self, actor, resource):
        kind = resource["resourceType"]
        self.calls.append(("create", kind))
        if self.fail_on == kind:
            self.fail_on = None
            raise FhirServerError(detail="down")
        stored = {**resource, "id": str(next(self._ids))}
        self.resources[(kind, stored["id"])] = stored
        return stored

    async def patch(self, actor, kind, resource_id, body):
        self.calls.append(("patch", kind))
        stored = self.resources.setdefault((kind, resource_id), {})
        for name, value in body.items():
            if value is None:
                stored.pop(name, None)
            else:
                stored[name] = value
        return stored

    async def read(self, actor, kind, resource_id):
        return self.resources[(kind, resource_id)]

    async def search(self, actor, kind, params):
        _, wanted = params["identifier"].split("|", 1)
        found = []
        for (k, _), r in self.resources.items():
            if k != kind:
                continue
            ids = r.get("identifier") or []
            ids = [ids] if isinstance(ids, dict) else ids
            if any(i.get("value") == wanted for i in ids):
                found.append(r)
        return found

    async def search_mine(self, actor, kind):
        return self.practitioners

    def made(self, kind):
        return [r for (k, _), r in self.resources.items() if k == kind]


@pytest.fixture
def fhir():
    fake = FakeFhir()
    with container.consultation_note.fhir_client.override(providers.Object(fake)):
        yield fake


class FakeAgents:
    def __init__(self):
        self.calls: list[tuple[str, list[str]]] = []
        self.answer: dict = {
            "soap": {
                "subjective": {
                    "chief_complaint": "Burning pain",
                    "history_of_present_illness": "Two weeks",
                    "associated_symptoms": ["Nausea", "Bloating"],
                },
                "objective": {"observations": ["Epigastric tenderness"]},
                "assessment": {
                    "possible_conditions": ["Gastritis"],
                    "clinical_reasoning": "Typical history",
                },
                "plan": {
                    "next_steps": ["Endoscopy"],
                    "when_to_seek_care": "Black stools",
                },
                "summary": "Dyspepsia for two weeks.",
            },
            "assessment": {"risk_level": "LOW"},
            "clinicalExtraction": {
                "conditions": [{"display": "Gastritis", "terminologySystem": "SNOMED"}],
                "observations": [
                    {
                        "display": "Pulse",
                        "value": "78",
                        "unit": "bpm",
                        "terminologySystem": "LOINC",
                    }
                ],
                "medicationRequests": [
                    {
                        "display": "Pantoprazole",
                        "dose": "40 mg",
                        "frequency": None,
                        "duration": "14 days",
                        "route": "Oral",
                        "terminologySystem": "RXNORM",
                    }
                ],
                "serviceRequests": [
                    {"display": "Upper GI endoscopy", "terminologySystem": "SNOMED"}
                ],
            },
        }
        self.fail = False

    async def consultation_workflow(self, actor, conversation):
        self.calls.append((actor.token, conversation))
        if self.fail:
            raise AgentServiceError(detail="HTTP 500")
        return self.answer


@pytest.fixture
def agents():
    fake = FakeAgents()
    with container.consultation_note.agents_client.override(providers.Object(fake)):
        yield fake


@pytest.fixture
def repo(fhir, agents):
    fake = FakeRepository()
    with container.consultation_note.repository.override(providers.Object(fake)):
        yield fake


@pytest.fixture
def claims(monkeypatch):
    current = {"value": dict(DOCTOR)}
    monkeypatch.setattr(dependencies, "decode_token", lambda _: current["value"])
    return current


def as_user(claims, user):
    claims["value"] = dict(user)


async def start(client, appointment="a1", **extra):
    body = {"appointment_id": appointment, "patient_id": "p1", **extra}
    response = await client.post(BASE, headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    return response.json()


# -- notes ------------------------------------------------------------------------


async def test_start_is_idempotent_per_appointment(client, claims, repo):
    first = await start(client)
    second = await start(client)
    assert first["note_id"] == second["note_id"]
    assert first["status"] == "in_review"
    assert first["draft"]["version"] == 0


async def test_note_waits_for_ai_when_asked(client, claims, repo):
    note = await start(client, with_ai=True)
    assert note["status"] == "waiting_for_ai"


async def test_other_doctor_cannot_start_or_read_it(client, claims, repo):
    note = await start(client)
    as_user(claims, {**DOCTOR, "sub": "doc2"})
    body = {"appointment_id": "a1", "patient_id": "p1"}
    assert (await client.post(BASE, headers=AUTH, json=body)).status_code == 409
    assert (
        await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)
    ).status_code == 404
    by_appt = await client.get(f"{BASE}/by-appointment/a1", headers=AUTH)
    assert by_appt.status_code == 404


async def test_other_organization_gets_404(client, claims, repo):
    note = await start(client)
    as_user(claims, {**DOCTOR, "activeOrganizationId": "org2"})
    response = await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)
    assert response.status_code == 404


async def test_missing_permission_is_403(client, claims, repo):
    as_user(claims, {**DOCTOR, "permissions": []})
    response = await client.post(
        BASE, headers=AUTH, json={"appointment_id": "a", "patient_id": "p"}
    )
    assert response.status_code == 403


# -- draft ------------------------------------------------------------------------


async def test_draft_save_and_stale_version(client, claims, repo):
    note = await start(client)
    url = f"{BASE}/{note['note_id']}/draft"
    soap = {"summary": "Fever", "subjective": {"chief_complaint": "Fever"}}
    saved = await client.put(
        url, headers=AUTH, json={"soap": soap, "expected_version": 0}
    )
    assert saved.status_code == 200
    assert saved.json()["draft"]["version"] == 1
    assert saved.json()["draft"]["soap"]["subjective"]["chief_complaint"] == "Fever"

    stale = await client.put(
        url, headers=AUTH, json={"soap": {"summary": "x"}, "expected_version": 0}
    )
    assert stale.status_code == 409
    again = await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)
    assert again.json()["draft"]["soap"]["summary"] == "Fever"


async def test_unknown_soap_field_is_422(client, claims, repo):
    note = await start(client)
    response = await client.put(
        f"{BASE}/{note['note_id']}/draft",
        headers=AUTH,
        json={"soap": {"diagnosis": "x"}, "expected_version": 0},
    )
    assert response.status_code == 422


# -- items ------------------------------------------------------------------------


async def test_add_item_is_confirmed_and_repeat_key_is_safe(client, claims, repo):
    note = await start(client)
    key = str(uuid4())
    body = {"kind": "condition", "key": key, "data": {"display": "  Gastritis "}}
    first = await client.post(
        f"{BASE}/{note['note_id']}/items", headers=AUTH, json=body
    )
    second = await client.post(
        f"{BASE}/{note['note_id']}/items", headers=AUTH, json=body
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["key"] == second.json()["key"] == key
    assert first.json()["data"] == {"display": "Gastritis"}
    assert first.json()["review_state"] == "confirmed"
    assert first.json()["origin"] == "doctor"
    assert len(repo.items) == 1


@pytest.mark.parametrize(
    "data",
    [{}, {"display": ""}, {"display": "x", "colour": "red"}, {"display": "x" * 501}],
)
async def test_invalid_item_is_422(client, claims, repo, data):
    note = await start(client)
    response = await client.post(
        f"{BASE}/{note['note_id']}/items",
        headers=AUTH,
        json={"kind": "observation", "data": data},
    )
    assert response.status_code == 422
    assert repo.items == []


# -- AI suggestions ------------------------------------------------------------------


def run_body(**extra):
    return {
        "kind": "soap",
        "model": "m1",
        "prompt_version": "v1",
        "soap": {"summary": "AI summary"},
        "items": [
            {"kind": "condition", "data": {"display": "Gastritis"}},
            {"kind": "service_request", "data": {"display": "Endoscopy"}},
            {"kind": "condition", "data": {"display": "   "}},
        ],
        **extra,
    }


async def ingest(client, claims, note_id, **extra):
    as_user(claims, AGENT)
    response = await client.post(
        f"{BASE}/{note_id}/ai-runs", headers=AUTH, json=run_body(**extra)
    )
    as_user(claims, DOCTOR)
    return response


async def test_ai_items_arrive_as_suggestions_and_leave_the_draft_alone(
    client, claims, repo
):
    note = await start(client, with_ai=True)
    saved = await client.put(
        f"{BASE}/{note['note_id']}/draft",
        headers=AUTH,
        json={"soap": {"summary": "Mine"}, "expected_version": 0},
    )
    assert saved.status_code == 200

    response = await ingest(client, claims, note["note_id"])
    assert response.status_code == 200, response.text

    after = (await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)).json()
    assert after["status"] == "ai_ready"
    assert after["draft"]["soap"]["summary"] == "Mine"
    assert after["ai_soap"]["summary"] == "AI summary"
    # The blank item was skipped, the other two are suggestions.
    assert [i["data"]["display"] for i in after["items"]] == ["Gastritis", "Endoscopy"]
    assert {i["review_state"] for i in after["items"]} == {"suggested"}
    assert {i["origin"] for i in after["items"]} == {"ai"}


async def test_doctor_picks_a_suggestion_into_the_note(client, claims, repo):
    note = await start(client, with_ai=True)
    await ingest(client, claims, note["note_id"])
    items = (await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)).json()[
        "items"
    ]
    key = items[0]["key"]
    picked = await client.patch(
        f"{BASE}/{note['note_id']}/items/{key}",
        headers=AUTH,
        json={"review_state": "confirmed", "data": {"display": "Gastritis, mild"}},
    )
    assert picked.status_code == 200
    assert picked.json()["review_state"] == "confirmed"
    assert picked.json()["data"]["display"] == "Gastritis, mild"
    # What the AI said first is kept.
    assert picked.json()["ai_data"] == {"display": "Gastritis"}

    # Removing it before it is in the record puts it back among the suggestions,
    # as the AI first said it (the doctor's edit is dropped).
    back = await client.patch(
        f"{BASE}/{note['note_id']}/items/{key}",
        headers=AUTH,
        json={"review_state": "suggested"},
    )
    assert back.status_code == 200
    assert back.json()["review_state"] == "suggested"
    assert back.json()["data"] == {"display": "Gastritis"}

    # An item the doctor wrote cannot become a suggestion.
    own = await client.post(
        f"{BASE}/{note['note_id']}/items",
        headers=AUTH,
        json={"kind": "condition", "data": {"display": "Reflux"}},
    )
    assert own.status_code == 200
    refused = await client.patch(
        f"{BASE}/{note['note_id']}/items/{own.json()['key']}",
        headers=AUTH,
        json={"review_state": "suggested"},
    )
    assert refused.status_code == 422


async def test_dismissed_suggestion_is_not_suggested_again(client, claims, repo):
    note = await start(client, with_ai=True)
    await ingest(client, claims, note["note_id"])
    items = (await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)).json()[
        "items"
    ]
    await client.patch(
        f"{BASE}/{note['note_id']}/items/{items[0]['key']}",
        headers=AUTH,
        json={"review_state": "rejected"},
    )
    await ingest(client, claims, note["note_id"])
    after = (await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)).json()[
        "items"
    ]
    assert len(after) == 2
    assert len(repo.runs) == 2


async def test_failed_run_marks_the_note(client, claims, repo):
    note = await start(client, with_ai=True)
    response = await ingest(
        client, claims, note["note_id"], status="failed", error="timeout", items=[]
    )
    assert response.status_code == 200
    after = (await client.get(f"{BASE}/{note['note_id']}", headers=AUTH)).json()
    assert after["status"] == "ai_failed"
    assert after["ai_soap"] is None


async def test_only_the_agent_can_ingest(client, claims, repo):
    note = await start(client)
    response = await client.post(
        f"{BASE}/{note['note_id']}/ai-runs", headers=AUTH, json=run_body()
    )
    assert response.status_code == 403
    as_user(claims, {**AGENT, "activeOrganizationId": "org2"})
    other = await client.post(
        f"{BASE}/{note['note_id']}/ai-runs", headers=AUTH, json=run_body()
    )
    assert other.status_code == 404


# -- transcripts ------------------------------------------------------------------


async def test_transcript_needs_content_and_is_linked_to_a_run(client, claims, repo):
    note = await start(client, with_ai=True)
    url = f"{BASE}/{note['note_id']}/transcripts"
    empty = await client.post(url, headers=AUTH, json={"source": "in_person"})
    assert empty.status_code == 422

    turns = [{"speaker": "Doctor", "text": "What brings you in?"}]
    stored = await client.post(
        url,
        headers=AUTH,
        json={
            "source": "in_person",
            "language": "en",
            "turns": turns,
            "raw_text": "what brings you in",
        },
    )
    assert stored.status_code == 200
    tid = stored.json()["transcript_id"]
    fetched = await client.get(f"{url}/{tid}", headers=AUTH)
    assert fetched.json()["turns"][0]["text"] == "What brings you in?"
    # What was heard before speakers were told apart is kept next to it.
    assert fetched.json()["raw_text"] == "what brings you in"

    ok = await ingest(client, claims, note["note_id"], transcript_id=tid)
    assert ok.status_code == 200
    missing = await ingest(client, claims, note["note_id"], transcript_id=99999)
    assert missing.status_code == 404


# -- accept -------------------------------------------------------------------------


async def fill(client, note_id, *, soap=None):
    """A note with a SOAP draft and one item of each kind, plus a suggestion left alone."""
    url = f"{BASE}/{note_id}"
    soap = soap or {
        "summary": "Dyspepsia",
        "subjective": {"chief_complaint": "Burning pain"},
        "plan": {"next_steps": ["Endoscopy"]},
    }
    saved = await client.put(
        f"{url}/draft", headers=AUTH, json={"soap": soap, "expected_version": 0}
    )
    assert saved.status_code == 200, saved.text
    keys = {}
    for kind, data in (
        ("condition", {"display": "Gastritis", "severity": "mild"}),
        ("observation", {"display": "Pulse", "value": "78", "unit": "bpm"}),
        ("medication_request", {"display": "Pantoprazole", "dose": "40 mg"}),
        ("service_request", {"display": "Upper GI endoscopy"}),
    ):
        added = await client.post(
            f"{url}/items", headers=AUTH, json={"kind": kind, "data": data}
        )
        assert added.status_code == 200, added.text
        keys[kind] = added.json()["key"]
    return keys


async def test_a_picked_medicine_carries_its_code_into_fhir(client, claims, repo, fhir):
    note = await start(client)
    nid = note["note_id"]
    coded = {
        "display": "Pantoprazole 40 mg tablet (delayed release)",
        "display_code": "314200",
        "display_system": "http://www.nlm.nih.gov/research/umls/rxnorm",
        "display_official": "pantoprazole 40 MG Delayed Release Oral Tablet",
        "dose": "1 tablet",
    }
    for data in (coded, {"display": "Some herbal syrup"}):
        added = await client.post(
            f"{BASE}/{nid}/items",
            headers=AUTH,
            json={"kind": "medication_request", "data": data},
        )
        assert added.status_code == 200, added.text
    assert (
        await accept(client, nid, idempotency_key="medicine-code-1")
    ).status_code == 200
    made = {
        m["medicationCodeableConcept"]["text"]: m["medicationCodeableConcept"]
        for m in fhir.made("MedicationRequest")
    }
    assert made["Pantoprazole 40 mg tablet (delayed release)"] == {
        "coding": [
            {
                "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                "code": "314200",
                "display": "pantoprazole 40 MG Delayed Release Oral Tablet",
            }
        ],
        "text": "Pantoprazole 40 mg tablet (delayed release)",
    }
    assert made["Some herbal syrup"] == {"text": "Some herbal syrup"}


@pytest.mark.parametrize(
    "extra",
    [
        {
            "display_code": "314200",
            "display_system": "https://made-up.example/medicines",
        },
        {"display_code": "314200"},
        {"display_system": "http://snomed.info/sct"},
    ],
)
async def test_a_medicine_code_needs_a_known_code_system(
    client, claims, repo, fhir, extra
):
    note = await start(client)
    response = await client.post(
        f"{BASE}/{note['note_id']}/items",
        headers=AUTH,
        json={
            "kind": "medication_request",
            "data": {"display": "Pantoprazole", **extra},
        },
    )
    assert response.status_code == 422, response.text


async def test_a_structured_dosage_becomes_fhir_timing_dose_and_quantity(
    client, claims, repo, fhir
):
    note = await start(client)
    nid = note["note_id"]
    data = {
        "display": "Paracetamol 500 mg tablet",
        "dose_value": "1",
        "dose_unit": "tablet",
        "frequency_count": "3",
        "period_value": "1",
        "period_unit": "d",
        "duration_value": "3",
        "duration_unit": "d",
        "route": "Oral route",
        "route_code": "26643006",
        "when": "PCM,PCV",
        "quantity": "9",
        "priority": "routine",
        "course_of_therapy": "acute",
        "patient_instruction": "After food",
    }
    added = await client.post(
        f"{BASE}/{nid}/items",
        headers=AUTH,
        json={"kind": "medication_request", "data": data},
    )
    assert added.status_code == 200, added.text
    assert (await accept(client, nid, idempotency_key="dosage-1")).status_code == 200
    (request,) = fhir.made("MedicationRequest")
    (dosage,) = request["dosageInstruction"]
    assert (
        dosage["text"]
        == "1 tablet Oral route 3 times a day after breakfast, after dinner for 3 days"
    )
    assert dosage["timing"]["repeat"] == {
        "frequency": 3,
        "period": 1,
        "periodUnit": "d",
        "when": ["PCM", "PCV"],
        "boundsDuration": {
            "value": 3,
            "unit": "days",
            "system": "http://unitsofmeasure.org",
            "code": "d",
        },
    }
    assert dosage["doseAndRate"][0]["doseQuantity"] == {"value": 1, "unit": "tablet"}
    assert dosage["route"]["coding"][0] == {
        "system": "http://snomed.info/sct",
        "code": "26643006",
        "display": "Oral route",
    }
    assert dosage["patientInstruction"] == "After food"
    assert request["dispenseRequest"]["quantity"] == {"value": 9, "unit": "tablet"}
    assert request["courseOfTherapyType"]["coding"][0]["code"] == "acute"
    assert request["category"][0]["coding"][0]["code"] == "outpatient"
    assert request["substitution"] == {"allowedBoolean": False}


@pytest.mark.parametrize(
    "extra",
    [
        {"frequency_count": "3"},
        {"frequency_count": "0", "period_unit": "d"},
        {"duration_value": "3"},
        {"duration_value": "3", "duration_unit": "years"},
        {"period_unit": "fortnight"},
        {"dose_value": "lots"},
        {"route_code": "oral"},
        {"course_of_therapy": "forever"},
        {"when": "TEATIME"},
        {"when": "MORN,MORN"},
    ],
)
async def test_a_badly_formed_dosage_is_refused(client, claims, repo, fhir, extra):
    note = await start(client)
    response = await client.post(
        f"{BASE}/{note['note_id']}/items",
        headers=AUTH,
        json={
            "kind": "medication_request",
            "data": {"display": "Pantoprazole", **extra},
        },
    )
    assert response.status_code == 422, response.text


async def accept(client, note_id, **body):
    return await client.post(f"{BASE}/{note_id}/accept", headers=AUTH, json=body)


async def test_accept_writes_fhir_and_a_version(client, claims, repo, fhir):
    note = await start(client)
    nid = note["note_id"]
    # Starting a note does not touch FHIR; the Encounter is made by accept.
    assert fhir.made("Encounter") == []
    await fill(client, nid)
    # An AI suggestion nobody confirmed must stay out of the record.
    await ingest(client, claims, nid)

    response = await accept(client, nid, idempotency_key="first-accept-1")
    assert response.status_code == 200, response.text
    version = response.json()
    assert version["version_no"] == 1
    assert version["replaces_composition_id"] is None
    assert [i["kind"] for i in version["content"]["items"]] == [
        "condition",
        "observation",
        "medication_request",
        "service_request",
    ]

    assert len(fhir.made("Condition")) == 1
    assert len(fhir.made("Observation")) == 1
    assert len(fhir.made("MedicationRequest")) == 1
    # Gastritis and Endoscopy were also suggested by the AI; only the doctor's count.
    assert len(fhir.made("ServiceRequest")) == 1

    composition = fhir.made("Composition")[0]
    assert composition["status"] == "final"
    assert composition["author"] == [{"reference": "Practitioner/7"}]
    sections = {s["title"]: s for s in composition["section"]}
    assert list(sections) == [
        "Summary",
        "Subjective",
        "Objective",
        "Assessment",
        "Plan",
    ]
    assert [e["reference"].split("/")[0] for e in sections["Plan"]["entry"]] == [
        "MedicationRequest",
        "ServiceRequest",
    ]
    assert sections["Objective"]["entry"][0]["reference"].startswith("Observation/")
    assert "Gastritis" in sections["Assessment"]["text"]["div"]

    encounter = fhir.made("Encounter")[0]
    assert encounter["status"] == "finished"
    assert "end" in encounter["period"]

    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert after["status"] == "accepted"
    items = {i["key"]: i for i in after["items"]}
    confirmed = [i for i in items.values() if i["review_state"] == "confirmed"]
    assert all(i["fhir_resource_id"] for i in confirmed)
    suggested = [i for i in items.values() if i["review_state"] == "suggested"]
    assert suggested and not any(i["fhir_resource_id"] for i in suggested)


async def test_accept_again_with_the_same_key_changes_nothing(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    await fill(client, nid)
    first = (await accept(client, nid, idempotency_key="same-key-123")).json()
    calls = len(fhir.calls)
    again = await accept(client, nid, idempotency_key="same-key-123")
    assert again.status_code == 200
    assert again.json()["composition_id"] == first["composition_id"]
    assert len(fhir.calls) == calls
    assert len(repo.versions) == 1


async def test_nothing_to_accept_twice(client, claims, repo, fhir):
    nid = (await start(client))["note_id"]
    await fill(client, nid)
    assert (await accept(client, nid)).status_code == 200
    assert (await accept(client, nid)).status_code == 409


async def test_empty_note_is_refused(client, claims, repo, fhir):
    nid = (await start(client))["note_id"]
    assert (await accept(client, nid)).status_code == 422
    assert fhir.made("Composition") == []


async def test_doctor_must_be_linked_to_a_practitioner(client, claims, repo, fhir):
    nid = (await start(client))["note_id"]
    await fill(client, nid)
    fhir.practitioners = []
    response = await accept(client, nid)
    assert response.status_code == 422
    assert "practitioner" in response.text.lower()


async def test_accept_needs_its_own_permission(client, claims, repo, fhir):
    nid = (await start(client))["note_id"]
    await fill(client, nid)
    as_user(claims, {**DOCTOR, "permissions": DOCTOR["permissions"][:-1]})
    assert (await accept(client, nid)).status_code == 403


async def test_amending_needs_a_reason_and_replaces_the_old_composition(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    keys = await fill(client, nid)
    v1 = (await accept(client, nid)).json()

    # Editing an accepted note makes it a draft again.
    await client.patch(
        f"{BASE}/{nid}/items/{keys['condition']}",
        headers=AUTH,
        json={"data": {"display": "Gastritis, healing"}},
    )
    assert (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()[
        "status"
    ] == "in_review"

    assert (await accept(client, nid)).status_code == 422
    v2 = await accept(client, nid, change_reason="Added the finding")
    assert v2.status_code == 200, v2.text
    assert v2.json()["version_no"] == 2
    assert v2.json()["replaces_composition_id"] == v1["composition_id"]

    compositions = fhir.made("Composition")
    assert len(compositions) == 2
    assert compositions[1]["status"] == "amended"
    assert compositions[1]["relatesTo"][0]["targetReference"] == {
        "reference": f"Composition/{v1['composition_id']}"
    }
    # The condition was updated in place, with the field the doctor cleared set to null.
    assert len(fhir.made("Condition")) == 1
    assert fhir.made("Condition")[0]["code"]["text"] == "Gastritis, healing"
    assert "severity" not in fhir.made("Condition")[0]

    versions = (await client.get(f"{BASE}/{nid}/versions", headers=AUTH)).json()
    assert [v["version_no"] for v in versions] == [1, 2]
    old = (await client.get(f"{BASE}/{nid}/versions/1", headers=AUTH)).json()
    assert old["content"]["items"][0]["data"]["display"] == "Gastritis"


async def test_removed_item_is_withdrawn_in_fhir_never_deleted(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    keys = await fill(client, nid)
    await accept(client, nid)
    await client.patch(
        f"{BASE}/{nid}/items/{keys['medication_request']}",
        headers=AUTH,
        json={"review_state": "rejected"},
    )
    assert (
        await accept(client, nid, change_reason="Stopped the medicine")
    ).status_code == 200
    assert fhir.made("MedicationRequest")[0]["status"] == "stopped"
    # And it is not listed in the new Composition.
    plan = {s["title"]: s for s in fhir.made("Composition")[1]["section"]}["Plan"]
    assert all(
        not e["reference"].startswith("MedicationRequest/") for e in plan["entry"]
    )
    patches = [c for c in fhir.calls if c == ("patch", "MedicationRequest")]
    await client.patch(
        f"{BASE}/{nid}/items/{keys['condition']}",
        headers=AUTH,
        json={"data": {"display": "Gastritis again"}},
    )
    await accept(client, nid, change_reason="Another edit")
    # The closed item is not patched a second time.
    assert [c for c in fhir.calls if c == ("patch", "MedicationRequest")] == patches


async def test_retry_after_a_failure_does_not_duplicate_records(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    await fill(client, nid)
    fhir.fail_on = "Composition"
    failed = await accept(client, nid, idempotency_key="retry-key-1")
    assert failed.status_code == 502
    assert (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()[
        "status"
    ] != "accepted"
    assert repo.versions == []

    ok = await accept(client, nid, idempotency_key="retry-key-1")
    assert ok.status_code == 200, ok.text
    for kind in ("Condition", "Observation", "MedicationRequest", "ServiceRequest"):
        assert len(fhir.made(kind)) == 1, kind
    assert len(fhir.made("Composition")) == 1


async def test_starting_a_note_does_not_call_fhir_and_accept_makes_the_encounter(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    assert fhir.calls == []
    assert (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()[
        "encounter_id"
    ] is None
    await fill(client, nid)
    assert (await accept(client, nid)).status_code == 200
    assert len(fhir.made("Encounter")) == 1
    assert fhir.made("Encounter")[0]["status"] == "finished"
    assert (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()["encounter_id"]


# -- analyze ------------------------------------------------------------------------

TURNS = [
    {"speaker": "Doctor", "text": "What brings you in?"},
    {"speaker": "Patient", "text": "Burning pain for two weeks."},
]


async def transcript(client, note_id, turns=TURNS):
    response = await client.post(
        f"{BASE}/{note_id}/transcripts",
        headers=AUTH,
        json={"source": "in_person", "turns": turns},
    )
    assert response.status_code == 200, response.text
    return response.json()["transcript_id"]


async def analyze(client, note_id, transcript_id):
    return await client.post(
        f"{BASE}/{note_id}/analyze", headers=AUTH, json={"transcript_id": transcript_id}
    )


async def test_analyze_turns_the_agent_answer_into_suggestions(
    client, claims, repo, agents
):
    note = await start(client, with_ai=True)
    nid = note["note_id"]
    await client.put(
        f"{BASE}/{nid}/draft",
        headers=AUTH,
        json={"soap": {"summary": "Mine"}, "expected_version": 0},
    )
    response = await analyze(client, nid, await transcript(client, nid))
    assert response.status_code == 200, response.text

    # The agent got the doctor's own token and one line per turn.
    token, conversation = agents.calls[0]
    assert token == "t"
    assert conversation == [
        "Doctor: What brings you in?",
        "Patient: Burning pain for two weeks.",
    ]

    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert after["status"] == "ai_ready"
    assert after["draft"]["soap"]["summary"] == "Mine"
    assert after["ai_soap"]["subjective"]["associated_symptoms"] == [
        "Nausea",
        "Bloating",
    ]
    kinds = {i["kind"]: i for i in after["items"]}
    assert set(kinds) == {
        "condition",
        "observation",
        "medication_request",
        "service_request",
    }
    assert {i["review_state"] for i in after["items"]} == {"suggested"}
    assert kinds["medication_request"]["data"] == {
        "display": "Pantoprazole",
        "dose": "40 mg",
        "duration": "14 days",
        "route": "Oral",
    }
    assert kinds["observation"]["data"]["unit"] == "bpm"


async def test_analyze_survives_an_odd_answer(client, claims, repo, agents):
    agents.answer = {
        "soap": {
            "subjective": "just a string",
            "summary": 5,
            "plan": {"next_steps": "rest"},
        },
        "clinicalExtraction": {
            "conditions": [{"display": "  "}, "junk", {"display": "Reflux"}],
            "observations": None,
        },
    }
    nid = (await start(client))["note_id"]
    response = await analyze(client, nid, await transcript(client, nid))
    assert response.status_code == 200, response.text
    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert after["ai_soap"]["summary"] == "5"
    assert after["ai_soap"]["plan"]["next_steps"] == ["rest"]
    assert [i["data"]["display"] for i in after["items"]] == ["Reflux"]


async def test_analyze_failure_is_recorded_and_reported(client, claims, repo, agents):
    nid = (await start(client, with_ai=True))["note_id"]
    tid = await transcript(client, nid)
    agents.fail = True
    response = await analyze(client, nid, tid)
    assert response.status_code == 502
    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert after["status"] == "ai_failed"
    runs = (await client.get(f"{BASE}/{nid}/ai-runs", headers=AUTH)).json()
    assert [r["status"] for r in runs] == ["failed"]
    # Trying again after the service is back works and leaves the note usable.
    agents.fail = False
    assert (await analyze(client, nid, tid)).status_code == 200


async def test_analyze_again_adds_nothing_twice_and_keeps_dismissals(
    client, claims, repo, agents
):
    nid = (await start(client))["note_id"]
    tid = await transcript(client, nid)
    await analyze(client, nid, tid)
    items = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()["items"]
    await client.patch(
        f"{BASE}/{nid}/items/{items[0]['key']}",
        headers=AUTH,
        json={"review_state": "rejected"},
    )
    await analyze(client, nid, tid)
    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()["items"]
    assert len(after) == len(items) == 4
    assert [i["review_state"] for i in after].count("rejected") == 1


async def test_analyze_needs_a_real_conversation(client, claims, repo, agents):
    nid = (await start(client))["note_id"]
    assert (await analyze(client, nid, 424242)).status_code == 404
    blank = await transcript(client, nid, [{"speaker": "Doctor", "text": "   "}])
    assert (await analyze(client, nid, blank)).status_code == 422
    assert agents.calls == []
    as_user(claims, {**DOCTOR, "sub": "doc2"})
    assert (await analyze(client, nid, blank)).status_code == 404


async def test_first_accept_fulfils_the_appointment_and_amending_does_not(
    client, claims, repo, fhir
):
    nid = (await start(client, appointment="appt-9"))["note_id"]
    keys = await fill(client, nid)
    assert (await accept(client, nid)).status_code == 200
    assert fhir.resources[("Appointment", "appt-9")]["status"] == "fulfilled"
    assert "end" in fhir.resources[("Appointment", "appt-9")]
    before = fhir.calls.count(("patch", "Appointment"))
    await client.patch(
        f"{BASE}/{nid}/items/{keys['condition']}",
        headers=AUTH,
        json={"data": {"display": "Gastritis, healing"}},
    )
    assert (await accept(client, nid, change_reason="Edit")).status_code == 200
    assert fhir.calls.count(("patch", "Appointment")) == before == 1


async def test_note_reports_its_version_and_latest_conversation(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    first = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert first["version_no"] == 0 and first["latest_transcript_id"] is None
    tid = await transcript(client, nid)
    await fill(client, nid)
    await accept(client, nid)
    after = (await client.get(f"{BASE}/{nid}", headers=AUTH)).json()
    assert after["version_no"] == 1 and after["latest_transcript_id"] == tid


# -- inpatient stays ----------------------------------------------------------------


def a_stay(
    fhir, *, status="in-progress", doctor="Practitioner/7", patient="Patient/p1"
):
    fhir.resources[("Encounter", "stay1")] = {
        "resourceType": "Encounter",
        "id": "stay1",
        "status": status,
        "class": {"code": "IMP"},
        "subject": {"reference": patient},
        "participant": [{"individual": {"reference": doctor}}],
    }


async def start_stay(client, **extra):
    body = {"patient_id": "p1", "encounter_id": "stay1", **extra}
    return await client.post(BASE, headers=AUTH, json=body)


async def test_a_note_needs_an_appointment_or_a_stay(client, claims, repo):
    response = await client.post(BASE, headers=AUTH, json={"patient_id": "p1"})
    assert response.status_code == 422


async def test_stay_note_has_no_appointment_and_is_found_by_the_stay(
    client, claims, repo, fhir
):
    a_stay(fhir)
    response = await start_stay(client)
    assert response.status_code == 200, response.text
    note = response.json()
    assert note["appointment_id"] is None
    assert note["encounter_id"] == "stay1"
    again = (await start_stay(client)).json()
    assert again["note_id"] == note["note_id"]
    found = await client.get(f"{BASE}/by-stay/stay1", headers=AUTH)
    assert found.json()["note_id"] == note["note_id"]


@pytest.mark.parametrize(
    "stay",
    [
        {"status": "finished"},
        {"doctor": "Practitioner/99"},
        {"patient": "Patient/other"},
    ],
)
async def test_stay_note_is_refused_for_the_wrong_stay(
    client, claims, repo, fhir, stay
):
    a_stay(fhir, **stay)
    assert (await start_stay(client)).status_code == 422


async def test_only_an_inpatient_encounter_can_hold_a_stay_note(
    client, claims, repo, fhir
):
    a_stay(fhir)
    fhir.resources[("Encounter", "stay1")]["class"] = {"code": "AMB"}
    assert (await start_stay(client)).status_code == 422


async def test_stay_note_accept_keeps_the_stay_open(client, claims, repo, fhir):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    await fill(client, nid)
    response = await accept(client, nid)
    assert response.status_code == 200, response.text
    # The stay goes on: no new Encounter, none finished, no appointment touched.
    assert fhir.made("Encounter") == [fhir.resources[("Encounter", "stay1")]]
    assert fhir.resources[("Encounter", "stay1")]["status"] == "in-progress"
    assert fhir.calls.count(("patch", "Appointment")) == 0
    # A stay has no SOAP note: its entries are written, but no Composition.
    assert fhir.made("Composition") == []
    assert response.json()["composition_id"] is None
    assert fhir.made("MedicationRequest")[0]["encounter"] == {
        "reference": "Encounter/stay1"
    }


async def test_stay_note_saved_again_needs_no_reason(client, claims, repo, fhir):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    await fill(client, nid)
    assert (await accept(client, nid)).status_code == 200
    await add_medicine(client, nid, {"display": "Paracetamol 500 mg tablet"})
    again = await accept(client, nid)
    assert again.status_code == 200, again.text
    assert again.json()["version_no"] == 2
    assert fhir.made("Composition") == []


async def add_medicine(client, nid, data, *, key=None):
    body = {"kind": "medication_request", "data": data}
    if key:
        body["key"] = key
    response = await client.post(f"{BASE}/{nid}/items", headers=AUTH, json=body)
    assert response.status_code == 200, response.text
    return response.json()["key"]


def medicine_named(fhir, name):
    return next(
        r
        for r in fhir.made("MedicationRequest")
        if r["medicationCodeableConcept"]["text"] == name
    )


async def test_stay_medicine_goes_on_until_stopped_or_until_its_end(
    client, claims, repo, fhir
):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    start_at = "2026-12-30T10:00:00+05:30"
    await add_medicine(
        client,
        nid,
        {
            "display": "Ceftriaxone",
            "frequency_count": "2",
            "period_unit": "d",
            "start": start_at,
        },
    )
    await add_medicine(
        client,
        nid,
        {
            "display": "Pantoprazole",
            "frequency_count": "1",
            "period_unit": "d",
            "duration_value": "5",
            "duration_unit": "d",
            "start": start_at,
        },
    )
    assert (await accept(client, nid)).status_code == 200
    open_ended = medicine_named(fhir, "Ceftriaxone")
    assert open_ended["category"][0]["coding"][0]["code"] == "inpatient"
    repeat = open_ended["dosageInstruction"][0]["timing"]["repeat"]
    assert repeat["boundsPeriod"] == {"start": start_at}
    assert "boundsDuration" not in repeat
    five_days = medicine_named(fhir, "Pantoprazole")
    bounds = five_days["dosageInstruction"][0]["timing"]["repeat"]["boundsPeriod"]
    assert bounds == {"start": start_at, "end": "2027-01-04T10:00:00+05:30"}


async def test_stopping_a_stay_medicine_keeps_it_with_the_reason(
    client, claims, repo, fhir
):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    key = await add_medicine(
        client, nid, {"display": "Ceftriaxone", "start": "2026-12-30T10:00:00+05:30"}
    )
    assert (await accept(client, nid)).status_code == 200
    stopped = {
        "display": "Ceftriaxone",
        "start": "2026-12-30T10:00:00+05:30",
        "status": "stopped",
        "stop_reason": "Culture negative",
        "stopped_at": "2026-12-31T09:00:00+05:30",
    }
    updated = await client.patch(
        f"{BASE}/{nid}/items/{key}", headers=AUTH, json={"data": stopped}
    )
    assert updated.status_code == 200, updated.text
    assert (await accept(client, nid, change_reason="Stopped")).status_code == 200
    resource = medicine_named(fhir, "Ceftriaxone")
    assert resource["status"] == "stopped"
    assert resource["statusReason"] == {"text": "Culture negative"}
    assert resource["note"][-1]["text"] == "Stopped: Culture negative"
    assert resource["note"][-1]["time"] == "2026-12-31T09:00:00+05:30"


async def test_a_stop_needs_a_reason(client, claims, repo, fhir):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    response = await client.post(
        f"{BASE}/{nid}/items",
        headers=AUTH,
        json={
            "kind": "medication_request",
            "data": {"display": "X", "status": "stopped"},
        },
    )
    assert response.status_code == 422 or response.status_code == 400, response.text


async def test_a_replacing_medicine_points_at_the_one_it_replaces(
    client, claims, repo, fhir
):
    a_stay(fhir)
    nid = (await start_stay(client)).json()["note_id"]
    old_key = await add_medicine(client, nid, {"display": "Ceftriaxone"})
    assert (await accept(client, nid)).status_code == 200
    old_id = next(
        i
        for (k, i), r in fhir.resources.items()
        if k == "MedicationRequest"
        and r["medicationCodeableConcept"]["text"] == "Ceftriaxone"
    )
    await add_medicine(client, nid, {"display": "Meropenem", "replaces": old_key})
    await client.patch(
        f"{BASE}/{nid}/items/{old_key}",
        headers=AUTH,
        json={
            "data": {
                "display": "Ceftriaxone",
                "status": "stopped",
                "stop_reason": "Replaced by Meropenem",
            }
        },
    )
    assert (
        await accept(client, nid, change_reason="Changed antibiotic")
    ).status_code == 200
    new = medicine_named(fhir, "Meropenem")
    assert new["priorPrescription"] == {"reference": f"MedicationRequest/{old_id}"}
    assert medicine_named(fhir, "Ceftriaxone")["status"] == "stopped"


async def test_an_outpatient_medicine_keeps_its_old_shape(client, claims, repo, fhir):
    nid = (await start(client))["note_id"]
    await add_medicine(
        client,
        nid,
        {
            "display": "Pantoprazole",
            "frequency_count": "1",
            "period_unit": "d",
            "duration_value": "5",
            "duration_unit": "d",
        },
    )
    assert (await accept(client, nid)).status_code == 200
    resource = medicine_named(fhir, "Pantoprazole")
    assert resource["category"][0]["coding"][0]["code"] == "outpatient"
    repeat = resource["dosageInstruction"][0]["timing"]["repeat"]
    assert "boundsPeriod" not in repeat
    assert repeat["boundsDuration"]["value"] == 5


@pytest.mark.asyncio
async def test_a_total_counted_in_tablets_is_written_in_tablets(
    client, claims, repo, fhir
):
    nid = (await start(client))["note_id"]
    await add_medicine(
        client,
        nid,
        {
            "display": "Pantoprazole 40 mg tablet",
            "dose_value": "40",
            "dose_unit": "mg",
            "quantity": "5",
            "quantity_unit": "tablet",
        },
    )
    assert (await accept(client, nid)).status_code == 200
    resource = medicine_named(fhir, "Pantoprazole 40 mg tablet")
    assert (
        resource["dosageInstruction"][0]["doseAndRate"][0]["doseQuantity"]["unit"]
        == "mg"
    )
    assert resource["dispenseRequest"]["quantity"]["value"] == 5
    assert resource["dispenseRequest"]["quantity"]["unit"] == "tablet"
