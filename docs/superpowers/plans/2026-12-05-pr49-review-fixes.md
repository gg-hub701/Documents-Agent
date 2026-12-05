# PR #49 Review Findings Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix every review finding in PR #49 and make template diagnostics reachable through the production task conversation.

**Architecture:** Keep the existing React diagnostics panel, tighten its pure generation gate, expose stored `TemplateInspection` records through a task-scoped read API, and query that API from the conversation view when a `template.diagnosed` event supplies an inspection ID.

**Tech Stack:** FastAPI, Pydantic, SQLAlchemy, React 19, TanStack Query, Vitest, pytest.

**Spec:** `tasks.md` T67 and the four findings recorded in PR #49 review.

## Global Constraints

- Preserve existing task-scoped authorization and never expose an inspection by ID alone.
- Keep contract types generated from `backend/openapi.json`.
- Preserve the existing visual language and do not add a second card hierarchy.
- Every behavior change starts with a failing test.

---

### Task 1: Correct the pure template generation gate

**Files:**
- Modify: `frontend/src/features/templates/templates.test.ts`
- Modify: `frontend/src/features/templates/templates.ts`
- Modify: `frontend/src/features/templates/TemplateDiagnosticsPanel.test.tsx`

**Interfaces:**
- Produces: `TemplateGenerationCheck.duplicateMappings: string[]`
- Produces: `summarizeMappings(...).mappedCount` counts required mapped fields only
- Produces: `missingFieldNames(...)` accepts backend field names containing `.` and `-`

- [x] Write tests for duplicate mappings, optional-field coverage, dotted/hyphenated missing fields, and blocked submit rendering.
- [x] Run the template tests and confirm the new cases fail for the expected reasons.
- [x] Implement duplicate detection, required-field intersection counting, and the backend-compatible field regex.
- [x] Re-run template tests and type checking.

### Task 2: Add task-scoped template inspection detail API

**Files:**
- Create: `backend/app/api/schemas/templates.py`
- Create: `backend/app/application/template_inspections.py`
- Create: `backend/app/api/routes/template_inspections.py`
- Modify: `backend/app/api/main.py`
- Create: `backend/tests/test_template_inspections_api.py`

**Interfaces:**
- Produces: `GET /api/v1/tasks/{task_id}/template-inspections/{inspection_id}`
- Produces: `TemplateInspectionDetail` with diagnostics, required fields, mappings, and data sources.

- [x] Write API tests for a valid inspection and for a cross-task inspection ID.
- [x] Run the API tests and confirm the endpoint is missing.
- [x] Add DTOs, the task-scoped SQLAlchemy query, and route registration.
- [x] Re-run API tests.

### Task 3: Integrate diagnostics into the production conversation

**Files:**
- Modify: `frontend/src/lib/api/routes.ts`
- Modify: `frontend/src/lib/api/client.ts`
- Modify: `frontend/src/lib/sse/taskEvents.ts`
- Modify: `frontend/src/features/templates/templates.ts`
- Create: `frontend/src/features/templates/TemplateInspectionPanel.tsx`
- Create: `frontend/src/features/templates/TemplateInspectionPanel.test.tsx`
- Modify: `frontend/src/features/conversation/ConversationPanel.tsx`
- Modify: `frontend/src/features/conversation/ConversationPanel.test.tsx`
- Regenerate: `backend/openapi.json`, `frontend/src/lib/api/schema.d.ts`, `frontend/src/lib/api/events.generated.ts`

**Interfaces:**
- Produces: `getTemplateInspection(taskId, inspectionId)`
- Produces: `TASK_EVENT_QUERY_KEYS.templateInspection(taskId, inspectionId)`
- Consumes: the latest `template.diagnosed` event in the cached task timeline.

- [x] Write an API client mapping test and a conversation integration test proving the panel appears after a cached diagnosis event.
- [x] Run the tests and confirm the production path does not render the panel.
- [x] Add the route/client/query hook/adapter and render `TemplateInspectionPanel` from `ConversationPanel`.
- [x] Re-run the frontend tests.

### Task 4: Regenerate contracts and verify the complete change

**Files:**
- Generated: `backend/openapi.json`
- Generated: `frontend/src/lib/api/schema.d.ts`
- Generated: `frontend/src/lib/api/events.generated.ts`

**Interfaces:**
- Produces: one consistent generated contract for the new endpoint.

- [x] Run `python scripts/contracts/export_openapi.py`.
- [x] Run `python scripts/contracts/generate_frontend_contracts.py`.
- [x] Run backend template/API tests.
- [x] Run frontend template/conversation tests.
- [x] Run frontend typecheck, lint, and build.
- [x] Review the final diff for unrelated changes.

### Task 5: Persist and announce inspections at task creation

**Files:**
- Modify: `backend/app/application/tasks.py`
- Modify: `backend/app/application/template_inspections.py`
- Modify: `backend/app/templates/generator.py`
- Modify: `backend/app/templates/parser.py`
- Modify: `backend/tests/test_template_inspections_api.py`

**Interfaces:**
- Produces: one persisted `TemplateInspection` per likely Office template
- Produces: a matching `template.diagnosed` event with the inspection ID

- [x] Write an API test proving task creation persists an inspection and event.
- [x] Run the test and confirm no inspection exists.
- [x] Inspect likely Office templates during task creation and append the diagnosis event.
- [x] Re-run the API test.
