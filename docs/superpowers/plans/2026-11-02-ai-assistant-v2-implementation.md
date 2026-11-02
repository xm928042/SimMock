# AI Assistant V2 Implementation Plan

Base branch: m1-foundation
Work branch: feature/ai-assistant-v2
Status: V2 implementation in progress on feature/ai-assistant-v2.

## Superseding delivery decision (2026-11-02)

The user explicitly superseded the original phase-gate / CI-driven process:
- Do not wait for CI or run CI as a development gate.
- Complete the remaining V2 backend and frontend functionality before one
  consolidated final audit.
- The final audit covers security, tenant isolation, workflow transitions,
  migrations/schema parity, frontend interaction and API contracts.
- Fix high-risk findings, then merge feature/ai-assistant-v2 into m1-foundation.
- The user will run the local Agent service and runtime tests after delivery.
- V2 is the only frontend assistant entry point. Do not restore or preserve a
  V1 dock/fallback/compatibility adapter.

The legacy phase checklist below is retained as implementation history only.
Any older instruction in it that requires phase-by-phase CI gates, V1 fallback,
or stopping before Phase 2 is superseded by this section.


## Phase 1 — Planning contracts and registry foundation

- [x] Add strict TaskPlan and PlannedStep contracts.
- [x] Validate dependency graphs and output references.
- [x] Add a server-owned ToolRegistry with immutable startup semantics.
- [x] Add LLM planner prompt construction and strict JSON parsing.
- [x] Add pure-contract tests (authored; execution is a separate gate).
- [x] Test-engineering acceptance PASS on 891fe93b: V2 Ruff + 112 focused pytest passed; full backend MySQL suite 5951 passed, 17 skipped; frontend typecheck/script tests/build passed. Exact evidence is in the Phase 1 review record.
- [ ] Adversarial audit PASS record (must cite exact final phase-1 commit range).
- [ ] Same-session GPT-6 second-pass review PASS on the same final phase-1 SHA (explicitly not independent).

## Phase 2 — Durable workflow state

- [ ] Add AIWorkflowTask and AIWorkflowStep ORM models. NOT STARTED — blocked by phase 1 gates.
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
- [ ] Preserve user prompt, plan and execution context on validation errors, tool failures, timeout and reconnect.
- [ ] Return typed, actionable errors (missing input, unknown tool, invalid reference, permission/approval required, retryable runtime failure).

## Phase 5 — AI assistant frontend redesign and task workspace

UX and interaction baseline: docs/superpowers/specs/2026-11-02-ai-assistant-v2-frontend-ux.md. This is a design artifact only; Phase 5 implementation remains blocked until Phases 1–4 pass all mandatory gates.

This is a first-class V2 deliverable, not a cosmetic follow-up. The existing compact chat dock must not be stretched into a workflow console.

### 5.1 Frontend architecture and migration

- [ ] Audit the current AI assistant route, dock, stores/composables, API client, streaming protocol and existing V1 behaviors before changing components.
- [ ] Define typed frontend contracts matching task, plan, step, clarification, approval, tool result and error responses.
- [ ] Separate conversation transport/state from task-workspace presentation; isolate V1 compatibility behind an adapter.
- [ ] Build the workspace as composable, independently testable components with explicit props/events and a single task state source.
- [ ] Use an explicit state machine for drafting, planning, needs-input, awaiting-approval, running, paused, succeeded, failed and cancelled.
- [ ] Keep responsive layouts based on container width; support narrow dock, desktop workspace and mobile viewport.
- [ ] Preserve keyboard navigation, focus management, IME composition, screen-reader labels, i18n, reduced motion and existing V1 chat behavior.

### 5.2 Task workspace experience

- [ ] Provide a dedicated task workspace with conversation/request context, plan overview, ordered step list/dependency graph and step detail.
- [ ] Show each step's tool, input preview, referenced upstream outputs, approval/grant requirement, progress, result and error.
- [ ] Show missing/ambiguous inputs as explicit clarification cards with suggested values and editable fields.
- [ ] Allow users to inspect and manually edit a proposed plan before confirmation; never silently execute changed write operations.
- [ ] Provide pause, cancel, resume, retry and refresh/reopen behavior backed by persisted server state.
- [ ] Display safe retry semantics and idempotency status to avoid accidental duplicate writes.
- [ ] Add clear empty, loading, streaming, stale, offline, permission-denied and partial-failure states.

### 5.3 Critical frontend reliability requirements

- [ ] A failed action-list/plan verification must never unmount or hide the lower workspace or destroy the user's draft.
- [ ] Keep the original prompt, editable plan and completed step results visible after a validation/runtime failure.
- [ ] Replace generic "Could not verify the action list. Cancel and try again" dead ends with localized, actionable diagnostics and a recover/edit/resubmit path.
- [ ] Handle malformed/partial streaming chunks, out-of-order events, duplicate events, reconnect and server-side task refresh without corrupting state.
- [ ] Render unknown future step states safely rather than crashing the workspace.
- [ ] Ensure error boundaries isolate a failed step panel from the overall workspace.

### 5.4 Frontend test acceptance

- [ ] Unit tests for state transitions, reducers/store, plan editing, reference display and error recovery.
- [ ] Component tests for clarification, approval, step status, retry and preserved draft behavior.
- [ ] Integration tests for V1 fallback and V2 task APIs/stream events.
- [ ] E2E tests at desktop, narrow and mobile widths, including refresh/reconnect and failed plan verification.
- [ ] Run vue-tsc, frontend unit/component tests, lint and production build; record exact commands and exit codes.
- [ ] Accessibility checks for keyboard-only operation, focus restoration and accessible error announcements.

## Phase 6 — End-to-end acceptance scenarios

- [ ] Scenario A: create project `test0101`.
- [ ] Create APIs `test01` and `test02` under that project.
- [ ] Configure `test01` response template to generate a randomized username.
- [ ] Configure `test02` to reference the previous `test01` invocation output and extract its username through a typed, validated step-output reference.
- [ ] Configure the login page/response to display that username.
- [ ] Execute the dependency chain and verify the actual returned username matches the upstream `test01` result.
- [ ] Verify missing parameters produce clarification UI; invalid references/tool permissions produce recoverable diagnostics; manual edits can be resubmitted.
- [ ] Verify refresh/reconnect/retry does not duplicate project/API creation or lose the user's task context.
- [ ] Verify the full scenario using backend integration tests and browser E2E tests, not only planner JSON assertions.

## Phase 7 — Release gates

- [ ] Run focused backend tests on MySQL.
- [ ] Run full backend test suite.
- [ ] Run frontend typecheck, unit/component/E2E tests and production build.
- [ ] Run challenger security review and boundary test engineer matrix.
- [ ] Review migration paths and schema parity.
- [ ] Verify V1 compatibility and feature-flagged rollout/rollback.
- [ ] Phase transition sign-off: all three mandatory gates PASS against the exact same final commit SHA before phase N+1; only then mark PR ready/mergeable.
- [ ] Merge to `m1-foundation` only after all release gates PASS and branch divergence/conflicts have been explicitly resolved and revalidated.

## Mandatory phase gates (all required)

See docs/superpowers/specs/2026-11-02-ai-assistant-v2-architecture.md §10 and
.codex/AI_ASSISTANT_V2_GATES.md.

- Model floor: GPT-6 or higher for implementation and every review role. No
  lower-tier delegation; unverifiable model identity means BLOCKED.
- Adversarial audit: PASS with commit range and closed findings.
- Test engineer: PASS with real MySQL 8 commands, exit codes and test counts.
- Structured second pass: same GPT-6 session, PASS with exact commit SHA; explicitly not independent.
- No next phase starts until all three are PASS.

Current status: Phase 1 is committed, but final test evidence and same-session second-pass review are
not yet evidenced. Phase 2 has not started. V1 frontend reliability fixes (stream
abort isolation and dock flex-layout protection) are being committed separately on
the work branch; the dedicated Phase 5 V2 task-workspace architecture and components
have not started and remain gated by the mandatory phase policy.

### CI evidence (2026-11-02)

- Repository-wide CI Run #153 / 41333585286 failed before tests: backend Ruff
  reported 62 legacy findings and frontend typecheck reported missing composables
  already absent from m1-foundation. Pytest was skipped. This is recorded as a
  baseline blocker, not counted as a V2 pass or as a V2 regression.
- A dedicated MySQL 8 phase-1 workflow now runs Ruff against V2 files and the
  focused planner/registry tests. Its completed result is still required.
