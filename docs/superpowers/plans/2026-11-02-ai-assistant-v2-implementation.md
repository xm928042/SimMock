# AI Assistant V2 Implementation Plan

Base branch: m1-foundation
Work branch: feature/ai-assistant-v2
Status: Phase 1 implementation committed; phase gate BLOCKED pending test execution and independent review

## Phase 1 — Planning contracts and registry foundation

- [x] Add strict TaskPlan and PlannedStep contracts.
- [x] Validate dependency graphs and output references.
- [x] Add a server-owned ToolRegistry with immutable startup semantics.
- [x] Add LLM planner prompt construction and strict JSON parsing.
- [x] Add pure-contract tests (authored; execution is a separate gate).
- [ ] Test-engineering acceptance PASS: focused pytest + Ruff in MySQL 8 CI; record exit codes and counts.
- [ ] Adversarial audit PASS record (must cite exact final phase-1 commit range).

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
- [ ] Phase transition sign-off: all three mandatory gates PASS before phase N+1; only then mark PR ready/mergeable.


## Mandatory phase gates (all required)

See docs/superpowers/specs/2026-11-02-ai-assistant-v2-architecture.md §10 and
.codex/AI_ASSISTANT_V2_GATES.md.

- Model floor: GPT-6 or higher for implementation and every review role. No
  lower-tier delegation; unverifiable model identity means BLOCKED.
- Adversarial audit: PASS with commit range and closed findings.
- Test engineer: PASS with real MySQL 8 commands, exit codes and test counts.
- Independent reviewer: separate GPT-6+ session, PASS with commit range.
- No next phase starts until all three are PASS.

Current status: Phase 1 is committed, but its test run and independent review are
not yet evidenced. Phase 2 has not started.


### CI evidence (2026-11-02)

- Repository-wide CI Run #153 / 41333585286 failed before tests: backend Ruff
  reported 62 legacy findings and frontend typecheck reported missing composables
  already absent from m1-foundation. Pytest was skipped. This is recorded as a
  baseline blocker, not counted as a V2 pass or as a V2 regression.
- A dedicated MySQL 8 phase-1 workflow now runs Ruff against V2 files and the
  focused planner/registry tests. Its completed result is still required.
