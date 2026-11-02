# AI Assistant V2 Architecture

Date: 2026-11-02
Status: implementation in progress
Base: m1-foundation
Implementation branch: feature/ai-assistant-v2

## 1. Goals

V2 turns one natural-language request into a reviewable, persistent task graph.
The assistant conversation remains the user-facing interaction surface, while a
workflow owns durable execution state.

The implementation is additive. V1 stays available until the V2 planner, workflow
store, tool adapters, and UI have passed the migration and acceptance gates.

## 2. Non-negotiable safety invariants

1. A model response is untrusted data. Parse it into strict Pydantic contracts.
2. The model cannot select a user, grant itself permissions, mint confirmation
   tokens, supply trusted database identifiers, or directly execute Python/SQL.
3. Tool names must resolve through a server-owned allow-list. Only tools with an
   enabled executor are included in the model manifest.
4. Every write step re-checks current account RBAC and project membership at
   execution time. A previous grant is not a substitute for current RBAC.
5. AI capability grant and per-step approval are separate gates. A grant allows
   a capability within its scope; it does not approve a particular payload.
6. The user approves a concrete preview/digest for each write step. The server
   constructs and verifies the final payload; the browser never becomes the
   source of truth for target ownership or authorization.
7. Every step has an idempotency key. Retries must not duplicate creates.
8. Task execution is resumable. A browser disconnect must not cancel committed
   work or lose task state.
9. Outputs are referenced by typed step-output references, not by guessed IDs.
10. Existing upstream response snapshots are reused. The workflow planner must
    arrange matching X-Mock-Session propagation for a dependent API test chain.

## 3. Target component boundaries

### Conversation layer

Owns chat history and message context. It does not own multi-step execution state.

### Intent and planning layer

Uses the active assistant model configuration to return JSON matching the V2 task
plan contract. It can identify missing information and ask focused questions.
The first implementation accepts only tools present in the server-generated registry
manifest. It cannot infer permission grants or confirmations.

### Tool registry

Each tool declares:
- namespaced stable name and versioned input schema;
- action class: read/create/update/delete;
- required RBAC permission;
- AI capability and grant mode;
- approval mode (all writes are per-step by default);
- project/context requirements;
- idempotency contract and server-side executor.

The registry is immutable after application startup. Descriptors without an enabled
executor are not advertised to the model.

### Permission and approval engine

For every write:
- check current RBAC and project scope;
- check the conversation-scoped capability grant where applicable;
- show a preview generated from server-validated inputs;
- require a separate per-step user confirmation bound to the exact payload digest;
- re-check RBAC, grant, target ownership, pre-image and digest immediately before
  writing.

Delete remains per-action approval and is never stored as a persistent grant.

### Workflow orchestrator

Persists task and step state. It owns dependency scheduling, retries, leases,
idempotency, pause/resume, approval wait states, cancellation and result references.
It never executes an unregistered tool.

### Verification layer

Runs explicit postconditions after writes and end-to-end tests after all dependency
steps complete. HTTP 200 alone is not proof of semantic correctness.

### UI

The floating assistant remains for small questions. Complex plans open a task view
with an overall summary, dependency graph, per-step status, missing inputs, approval
requests, diffs, retry details and final verification.

## 4. Plan contract

The first code slice introduces:
- TaskPlan: goal, summary, up to 50 steps and clarifications;
- PlannedStep: stable ID, namespaced tool, typed input object and dependencies;
- StepOutputReference: a declarative output pointer;
- DAG validation: unknown dependencies, cycles and undeclared output dependencies
  are rejected;
- ToolRegistry review: unknown/unwired tools are rejected, inputs are validated
  against Pydantic schemas, missing required fields are returned as clarifications.

The model does not return task IDs, step states, authorization decisions, confirmation
tokens, execution outputs or trusted entity IDs.

## 5. Workflow state model

Target task states:

- draft
- waiting_input
- waiting_permission
- ready
- running
- waiting_approval
- partially_failed
- completed
- cancelled

Target step states:

- pending
- ready
- waiting_approval
- running
- succeeded
- failed
- skipped
- cancelled

Allowed task transitions are enforced by the workflow service, not by the UI.
A step is runnable only when all dependencies are succeeded and the required
permission and approval gates have passed.

## 6. Persisted records

The next implementation slice adds two tables:
- ai_workflow_tasks: owner, conversation, optional project scope, goal, plan JSON,
  status, plan version, timestamps, cancellation and lease metadata;
- ai_workflow_steps: task, stable step key, tool name, schema version, validated
  input, dependency IDs, output reference, attempts, idempotency key, action ID,
  error code and timestamps.

The migration must support the repository's two database creation paths:
Alembic databases may have foreign keys; mockapi_schema.sql deployments keep the
zero-foreign-key contract. The DDL, ORM and migration must be synchronized.

## 7. Existing capabilities to reuse

- Project creation: existing project payload and confirmation logic.
- API creation: existing POST /projects/{project_id}/apis schema, validation,
  permission and audit behavior.
- Example creation: existing POST /apis/{api_id}/examples validation, versioning,
  upstream reference scan and audit behavior.
- Response templates: existing write_actions preview/apply/undo and digest logic.
- Data bank: existing operation CRUD and read-only SQL validation.
- Cross-API data: existing upstream snapshot service and typed session scope.
- Usage/audit: existing record_usage and audit_writer.

No second copy of business validation should be introduced in the AI adapter layer.
Adapters should delegate to the same service primitives as human requests.

## 8. Rollout and compatibility

V2 is initially opt-in. V1 endpoints and message formats remain functional while
new endpoints are added under /ai/assistant/v2. A feature flag or explicit frontend
entry point enables it. Do not silently route existing V1 chat messages through an
incomplete workflow implementation.

A migration downgrade may remove workflow records but must not mutate V1
conversation, AIAction, grant, API, example or upstream snapshot data.

## 9. Acceptance gates

- Contract tests: strict parsing, malformed JSON, duplicate step IDs, unknown
  dependencies, cycles, bad output references and max-step limits.
- Registry tests: duplicate names, frozen registry, unknown/unwired tools,
  schema mismatch, missing required fields and per-step approval metadata.
- Workflow tests: transition matrix, concurrent claim, lease expiry, retry,
  idempotent create, cancellation, resume and out-of-order dependencies.
- Security tests: cross-user task access, cross-project references, role downgrade
  after planning, grant expiry/revocation, token replay and changed pre-image.
- Integration tests: create project -> create two APIs -> create examples -> bind
  upstream reference -> invoke source then target with one X-Mock-Session -> verify
  rendered username.
- Frontend tests: plan editing, clarification input, per-step approval, progress,
  refresh/resume, small viewport and wide task workspace.


## 10. Mandatory implementation and review governance

### Model floor

All AI-assisted code changes, challenger audits, test-engineering reviews and
structured second-pass reviews for this V2 work must use GPT-6 or a higher model. Do not
delegate any part of this work to a lower-tier model. The responsible session must
record the model/version it can actually verify. If GPT-6-or-higher execution or
identity cannot be verified, pause the affected gate and mark it BLOCKED; never
silently downgrade or label a lower-tier review as equivalent. GitHub/file tools
are transport and repository operations, not reasoning/review models. In this web
workflow, one GPT-6+ session performs review roles sequentially; no subagent or
separate reviewer session is assumed.

### Three mandatory gates for every phase

A phase is not complete until all three gates have a PASS record tied to the exact
commit range:

1. **Adversarial code audit** — read-only challenge of correctness, authorization,
   tenant/project isolation, TOCTOU, injection, data exposure, retry/idempotency,
   migration compatibility, error handling and frontend/backend contracts.
   Findings must be fixed and re-audited or explicitly accepted by the user.
2. **Test-engineering acceptance** — run the phase test matrix in the documented
   supported environment, include boundary/equivalence tests, and record exact
   commands, environment, exit codes and pass/fail counts. A test that was merely
   authored or collected is not a passing test.
3. **Structured second-pass review record** — after Gates A and B, the same
   GPT-6-or-higher session reopens the exact diff and both gate reports, challenges
   assumptions, checks finding dispositions, and verifies evidence. Record model,
   session, exact SHA/range, findings and disposition. Explicitly label it
   “same-session second-pass; not independent”; never claim third-party assurance.

### Phase transition rule

No code for phase N+1 may be started until phases N's three gates all read PASS,
all high/critical findings are closed, and the review record references the final
phase commit. Any post-review code change reopens the affected gates. The current
phase remains BLOCKED while a gate is pending, unavailable or unverifiable.


## 11. Continuous integration for phase gates

The repository-wide CI remains authoritative for whole-repository health. A V2
feature-branch run may additionally be blocked by legacy repository lint/typecheck
failures. Those failures must be recorded, not hidden or silently waived.

`.github/workflows/ai-assistant-v2.yml` separately runs the phase-specific Ruff
and pytest matrix on MySQL 8. A focused green run proves only the V2 contract slice;
it does not convert a red repository-wide CI run to green. Both results remain in
the phase evidence record.
