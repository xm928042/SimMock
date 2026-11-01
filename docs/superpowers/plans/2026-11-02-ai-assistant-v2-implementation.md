# AI Assistant V2 Implementation Plan

Base branch: m1-foundation
Work branch: feature/ai-assistant-v2
Status: phase 1 started

## Phase 1 — Planning contracts and registry foundation

- [x] Add strict TaskPlan and PlannedStep contracts.
- [x] Validate dependency graphs and output references.
- [x] Add a server-owned ToolRegistry with immutable startup semantics.
- [x] Add LLM planner prompt construction and strict JSON parsing.
- [x] Add pure-contract tests.
- [ ] Run backend tests and ruff in the project MySQL test environment.
- [ ] Challenger review of the first implementation diff.

## Phase 2 — Durable workflow state

- [ ] Add AIWorkflowTask and AIWorkflowStep ORM models.
- [ ] Add reversible Alembic migration after 0072.
- [ ] Synchronize mockapi_schema.sql and model metadata.
- [ ] Add transactional step claiming, leases and idempotency keys.
- [ ] Add task/step read, cancel, resume and approval APIs.
- [ ] Add migration upgrade/downgrade tests on an isolated MySQL database.

## Phase 3 — Tool adapters and business coverage

- [ ] Add server-side adapters for project.create, api.create and api_example.create.
- [ ] Reuse existing API and Example schema validation, RBAC and audit services.
- [ ] Add response_template.update, data_bank operations and test tools.
- [ ] Add typed references for API IDs and upstream response fields.
- [ ] Propagate a caller-provided X-Mock-Session through dependent API tests.
- [ ] Add endpoint and integration tests. Do not advertise adapters before they are wired.

## Phase 4 — Planner/runtime integration

- [ ] Resolve active AI settings and usage accounting for planning calls.
- [ ] Persist plan proposals and clarification messages.
- [ ] Review plan against the live registry before showing it to the user.
- [ ] Require scoped AI grants and per-step preview/approval for writes.
- [ ] Execute ready steps in topological order, resume after approval/retry.
- [ ] Keep the existing V1 stream as a compatibility fallback.

## Phase 5 — Task workspace UI

- [ ] Add a dedicated task workspace rather than expanding the 380px chat dock.
- [ ] Render plan summary, graph, missing inputs, grants, per-step diff and state.
- [ ] Add pause/cancel/resume/retry and refresh persistence.
- [ ] Use container-width breakpoints for diff and step detail layouts.
- [ ] Preserve keyboard, IME, i18n and existing V1 chat behaviors.

## Phase 6 — Release gates

- [ ] Run focused backend tests on MySQL.
- [ ] Run full backend test suite.
- [ ] Run vue-tsc and frontend tests/build.
- [ ] Run challenger security review and boundary test engineer matrix.
- [ ] Review migration paths and schema parity.
- [ ] Open a draft PR to m1-foundation only after all phase gates pass.
