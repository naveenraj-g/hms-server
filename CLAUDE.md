# HMS Server — Architecture Guide

REST API for the hospital management system: FastAPI + PostgreSQL, built on the
same infrastructure as the sibling `fhir-server`. It verifies bearer JWTs and
enforces permissions itself. Domain modules so far: `files` and `consultation_note`.

## Stack

FastAPI + Uvicorn, PostgreSQL 15 (asyncpg), SQLAlchemy 2.0 async, Alembic,
Redis 7 (rate limiting, caching), dependency-injector, pydantic-settings,
PyJWT against the IAM's JWKS, **uv** (the only package manager: `uv add`,
`uv run`), Python 3.14.

## Layout

```
app/
├── auth/        # JWT verification (JWKS) and require_permission()
├── core/        # config, database, logging, redis, cache, pagination, request context
├── di/          # container.py, modules/<name>.py, dependencies/<name>.py
├── integrations/ # external service clients; only these import the SDKs
├── errors/      # ApplicationError hierarchy, handlers, the one error body
├── middleware/  # request id, access log, rate limit
├── models/      # SQLAlchemy models; shared/tenant_audit.py
├── repository/  # all database access
├── schemas/     # Pydantic request / response models
├── services/    # business rules
└── routers/     # one package per domain + discovery in __init__.py
```

**Router → Service → Repository → Model.**

## Adding a module (example: `ward`)

1. `app/models/ward/` — model on `Base` with `TenantAuditMixin`; import it in
   `migrations/env.py`, then `just migrate-generate "add_ward"` and review the file.
2. `app/schemas/ward/` — request and response models.
3. `app/repository/ward/` — `@trace_methods` class; one session per method
   (`async with self.session_factory() as session:`), no lazy loading.
4. `app/services/ward/` — `@trace_methods` class; raises `app/errors/domain.py` errors.
5. `app/di/modules/ward.py`, `app/di/dependencies/ward.py`, and the container
   block in `app/di/container.py`.
6. `app/routers/ward/` — `router = APIRouter(prefix="/wards", tags=["Wards"])`.
   Export it in `app/routers/__init__.py` (import and `__all__`), add `ward` to
   `routes.enabled`, and describe the tag in `app/core/openapi_tags.py`.
7. Tests under `tests/`.

## Rules

- **Tenancy:** every table has `tenant_id`, taken from the token's
  `activeOrganizationId`; `created_by` / `updated_by` come from `sub`. None of
  them is a request body field. Every query filters by tenant, and another
  organization's record is a 404, never a 403.
- **IDs:** internal `id` primary key, never exposed; APIs use a sequence-backed
  public `<name>_id` (`BigInteger`).
- **Auth:** every route under `/api/v1` needs a bearer token; each route adds
  `require_permission("<name>", "<action>")`. A token without an active
  organization is a 403. Only the health probes and the docs are open.
- **Errors:** raise an `ApplicationError` subclass. Every error is
  `{"error": {"code", "message", "details"}, "request_id"}`.
- **Lists:** `Depends(ListParams)` (`limit`, `offset`, `sort`, `total_mode`).
- **OpenAPI:** give every route an `operation_id`, `summary` and `description`.

## Configuration

Real env var > `.env` > `configs/config.yaml` + `configs/cache.yaml` > defaults.
`.env` holds secrets only (`HMS_DATABASE_URL`, `REDIS_URL`, `IAM_JWKS_URL`,
`IAM_ISSUER`, `FILENEST_API_KEY`, `FILENEST_PROJECT_ID`). Nested override: `RATE_LIMIT__BACKEND=memory`. `routes.enabled`
decides which routers are mounted; `["all"]` mounts every one.

## Consultation notes (`consultation_note`, `/api/v1/consultation-notes`)

The doctor's working draft of a visit, fed by AI suggestions. Three layers, one direction:
the AI proposal (immutable `consultation_note_ai_runs`), the doctor's draft (this module's
tables), and the accepted record (a FHIR Composition plus Condition, Observation,
ServiceRequest and MedicationRequest, written only by the accept step).
Nothing in FHIR is ever a draft.

A medication item carries its dosage as numbers (`MedicationRequestData`: `dose_value`, `dose_unit`, `frequency_count`,
`period_value`, `period_unit` h|d|wk|mo, `duration_value`, `duration_unit` d|wk|mo, `as_needed`, `when` (comma-separated HL7 EventTiming codes: MORN, AFT, EVE, NIGHT, WAKE, HS, ACM/PCM/CM, ACD/PCD/CD, ACV/PCV/CV, AC/PC/C; written as `timing.repeat.when`), `route` + `route_code`
(SNOMED CT), `quantity`, `course_of_therapy`, `priority`, `reason`) and the old free-text `dose`, `frequency`, `duration`,
`route`, used only when the numbers are absent (older notes, the AI's suggestions). `fhir_mapping.medication_request` writes
`dosageInstruction[0]` (`text` built from the numbers, `timing.repeat` with `boundsDuration`, `doseAndRate.doseQuantity`,
`route`, `asNeededBoolean`), `dispenseRequest` (`quantity`, `expectedSupplyDuration`), `courseOfTherapyType`, `category`
outpatient and `substitution.allowedBoolean` false. The validator refuses a non-numeric or non-positive number and an unknown unit.

- **Inpatient stays:** a note may belong to an inpatient stay instead of an appointment: `POST /consultation-notes` with `encounter_id` (the stay's existing inpatient Encounter, class IMP, in progress, this doctor a participant, checked against FHIR) and NO `appointment_id`; found with `GET /consultation-notes/by-stay/{encounter_id}`; one note per stay (partial unique index on `(tenant_id, encounter_id)` where `appointment_id IS NULL`, migration `c4d8e2f61a35`). Accepting such a note writes its entries (Condition, Observation, MedicationRequest, ServiceRequest), all pointing at the stay's Encounter, but NO Composition (a stay has no SOAP note; the version row's `composition_id` is null, migration `d5e9f3a72b46`), and does NOT finish the Encounter or fulfil an appointment (the stay ends at discharge); a later accept needs NO reason (an outpatient note saved again does).
- Tables: `consultation_notes` (one per appointment; owns the SOAP draft as JSON and
  `draft_version` for optimistic locking), `consultation_note_items` (one row per
  condition/observation/medication/order; `review_state` suggested | confirmed | rejected;
  `ai_data` is what the AI first said and never changes; `key` is its stable uuid; `norm`
  is its lower-cased text, so a later AI run does not suggest the same thing again, even
  one the doctor dismissed), `consultation_note_ai_runs`, `consultation_note_transcripts` (each keeps both versions of a spoken conversation: `turns`, diarized into Doctor and Patient, and `raw_text`, what the speech-to-text heard before speakers were told apart; audio is not stored).
- AI suggestions are NOT applied to the draft. Items arrive `suggested` and the doctor
  confirms them into the note (or rejects them); the AI's SOAP is returned as `ai_soap`
  for a side panel. Doctor-added items are `confirmed` at once. Items are plain text
  (`display`, dose...), no codes yet; the shapes are in `schemas/consultation_note`.
- A note belongs to the doctor who started it (`owner_user_id` = token `sub`); for anyone
  else it is a 404. The AI agent calls `POST /{note_id}/ai-runs` with its own
  `consultation_note:ingest` permission, which is limited to the tenant, not the owner.
- Permissions to add in IAM: `consultation_note:create|read|update|accept` (doctors),
  `consultation_note:ingest` (the AI service account). The doctor's token also needs the
  FHIR permissions of what accept writes (`condition`, `observation`, `medication_request`,
  `service_request`, `encounter`, `composition` create/read/update, `practitioner:read`).
- Status: waiting_for_ai -> ai_ready | ai_failed; in_review; accepted (accept step).
- Tests: `tests/integration/test_consultation_notes.py` uses an in-memory repository (the
  tables use sequences, which SQLite lacks); the SQL itself was run against Postgres by hand.
- **Accept** (`POST /{note_id}/accept`, `fhir_mapping.py`, `integrations/fhir`): this server
  calls fhir-server DIRECTLY (`fhir.base_url`) with the doctor's own token (`AuthUser.token`),
  so fhir-server applies its own permissions. In order: the doctor's Practitioner
  (`GET /practitioners/me`; unlinked account = 422), the Encounter (class AMB, created and
  finished here; starting a note never calls FHIR, which keeps it fast), each confirmed
  item as its own resource (identifier `urn:hms:consultation-note-item|<key>`, looked up before
  creating, then updated by merge-patch with `null` for cleared fields), then the Composition
  last (identifier `urn:hms:consultation-note-version|<note_id>-v<n>`; five sections Summary,
  Subjective, Objective, Assessment, Plan with an XHTML narrative each; `section.entry` lists
  the resources), then the `consultation_note_versions` row and status `accepted` in one
  transaction. Retrying is safe (identifiers, plus `idempotency_key`). Version 2 and later
  need `change_reason`; the new Composition is `amended` with `relatesTo` replaces; the old one
  stays. An item the doctor removes after it was written is marked entered-in-error (Condition,
  Observation), revoked (ServiceRequest) or stopped (MedicationRequest), never deleted.
  Editing an accepted note makes it `in_review` again; accepted means "no change since the
  last version". Suggestions nobody confirmed never reach FHIR.
- Checked against the real fhir-server code with a throwaway SQLite copy of it (the fhir-server
  test harness plus an auth override, on another port) and this Postgres: all of the above.
- **Analyze** (`POST /{note_id}/analyze`, `integrations/agents`, `agent_mapping.py`): sends a stored
  transcript to the AI agents (`agents.base_url`, port 8018; `POST /api/agent/consultation-workflow`
  = SOAP + assessment + extraction in ONE call) with the doctor's own token, reads the answer
  defensively (an LLM: missing keys, strings for lists) and records it as one `soap` run whose items
  arrive `suggested`. A failed call is recorded as a failed run (status `ai_failed`) and answers 502.
  The diarization socket (`/ws/diarize`) is opened by the doctor's browser, not by this server.
- First accept also sets the Appointment `fulfilled` (best effort).
- Next: compare (AI vs draft vs version), the gateway's `/gql/hms` fields, a Provenance for the AI.

## Files (FileNest)

`files` has no table. Apps get an upload token or download URL from HMS and never
see the API key. A file's organization is the `hms_org_id` metadata set on the
upload token, which only single-request uploads keep, hence `max_size` < 5 MiB.

## Migrations

`migrations/env.py` adds `CREATE SEQUENCE` for the sequences a migration uses and
creates each Postgres enum once (shared enums are `create_type=False`). Never
edit a migration that has been deployed.

## Logging

One line per event, configured by `logging:` in `config.yaml`. Every route
handler logs `route.<operation_id>` itself; services and repositories use
`@trace_methods`. Structured data goes in `extra={...}`, never f-strings.
The caller is `actor_user_id` / `actor_org_id` (added automatically).
`debug_payloads` writes patient data to the log: local development only.

## Commands

`just up` (Postgres + Redis), `just migrate`, `just dev` (port 8002, docs at
`/docs`), `just test`, `just format`.
