# AI Assistant V2 — Phase 1 gate record

Date: 2026-11-02
Branch: feature/ai-assistant-v2
Base: m1-foundation current head at 42b92f9cc989e54b4280270f47ddb9cae229bfe1 (rechecked 2026-11-02)
Implementation baseline reviewed: 4903fd91e3be99b297993128cfa96f7f53bfc77d
Gate policy/test hardening commit: 6aa480ac99fe9366b731dc400cd06ea0cf90b6cb

## Model identity

- Implementation: GPT-6 (current implementation session).
- Adversarial audit: pending; must be separately recorded in this GPT-6 session.
- Test engineering: GitHub Actions executes the mechanical test suite; this is
  execution evidence, not a model reviewer.
- Historical wording only: the separate-session requirement below is superseded by the 2026-11-02 same-session review-process correction recorded at the end of this file.

## Gate A — adversarial audit

Status: PENDING

Preliminary implementation-author self-check only (not an adversarial PASS):
- Strict Pydantic JSON model with extra fields forbidden.
- Planner sees only server-generated manifest and allowlisted page context.
- Only tools with enabled executors are advertised.
- Write descriptors declare RBAC, grant mode and per-step approval.
- DAG checks unknown steps, cycles and undeclared step-output dependencies.
- Cycle-validation test assertion was corrected to expect Pydantic ValidationError.
- A full adversarial review is still outstanding; it will be performed as a distinct review pass in the current GPT-6 session.

## Gate B — test-engineering acceptance

Status: BLOCKED — initial repository CI stopped before running V2 pytest.

GitHub Actions CI run:
- Run: 153
- Run ID: 41333585286
- Commit: 6aa480ac99fe9366b731dc400cd06ea0cf90b6cb
- URL: https://github.com/xm928042/Ww-MockPlatfrom/actions/runs/41333585286
- Backend job: FAILED at repository-wide Ruff step; 62 pre-existing lint findings
  reported in legacy modules; Pytest was SKIPPED.
- Frontend job: FAILED at vue-tsc with unresolved imports of
  @/composables/useDrawerSize and @/composables/useScrollHint in existing views/
  components; frontend test and build steps were SKIPPED.
- Historical baseline note (must not be reused as current evidence): the Run #153
  log reported unresolved imports for `@/composables/useDrawerSize` and
  `@/composables/useScrollHint`. A fresh repository read on 2026-11-02 confirms
  both files now exist on the current `m1-foundation` head
  (`42b92f9cc989e54b4280270f47ddb9cae229bfe1`) and on the current feature branch.
  Their implementations differ between branches, so the historical failure needs
  a fresh typecheck against the current feature head before it can be classified.
  The old Run #153 failure still means that run did not execute frontend tests/build;
  it is not a current typecheck result and is not a V2 pass.
- V2-specific test result: NOT RUN in this workflow; no pass is claimed.

A dedicated workflow `.github/workflows/ai-assistant-v2.yml` has been added to
run V2 Ruff and focused planner/registry pytest on an isolated MySQL 8 service.
Its run must complete before the focused test gate can be assessed.

Still required for full Gate B:
- focused V2 Ruff and pytest with exact counts/exit codes from the dedicated
  workflow on the current final phase-1 SHA (the workflow-run lookup available here
  only returns PR-triggered runs, so an empty result is not evidence of a push run);
- Five additional boundary cases were added in commit
  d9957480c709b6504e54366991164b4e51ba41ac:
  exact 4000-character request limit; scheme-relative route and boolean ID
  rejection; duplicate nested JSON keys; non-object JSON root; unterminated
  JSON fence. These tests are authored only and have NOT been executed.
- full backend MySQL suite or a separately approved, evidence-based disposition;
- migration upgrade/downgrade when a schema-changing phase is reached;
- frontend typecheck/tests/build when frontend changes are introduced.

## Gate C — structured second-pass review (same-session, not independent)

Status: PENDING

No separate reviewer session is assumed or required in this web workflow. After Gates A
and B, the same GPT-6 session must perform a fresh second pass over the exact final
phase-1 diff and Gate A/B evidence, recording findings and sign-off as
“same-session second-pass; not independent”. This does not provide third-party assurance.

## Phase transition decision

BLOCKED — do not start Phase 2. Phase 1 becomes DONE only when Gates A, B and C
all read PASS against the same final commit SHA.


---

## Evidence refresh — 2026-11-02, final Phase 1 candidate 891fe93b

This section supersedes the historical Gate B BLOCKED narrative above. All
evidence below is from the same feature-branch head, `891fe93b` (full SHA prefix
as exposed by GitHub Actions), not from the earlier baseline runs.

### Gate B — test-engineering acceptance

Status: **PASS** for Phase 1 contracts/registry scope.

- V2 workflow: run 41401977040
  (https://github.com/xm928042/Ww-MockPlatfrom/actions/runs/41401977040)
- Job: `phase-1-contracts`, job ID 125135644414; conclusion success.
- Environment: GitHub Actions Linux runner, Python 3.13.17, MySQL 8.0.46 service.
- Ruff command: `ruff check app/services/ai_assistant/v2 tests/test_ai_assistant_v2_planner.py`; output `All checks passed!`; exit code 0.
- Focused command: `pytest -q tests/test_ai_assistant_v2_planner.py`; **112 passed in 4.42s**, no failures/skips; exit code 0.
- Full CI run: 41401977021
  (https://github.com/xm928042/Ww-MockPlatfrom/actions/runs/41401977021)
- Backend job ID 125135632196; full command `pytest -q`; **5951 passed, 17 skipped** in 1149.58s; exit code 0. Environment Python 3.13.17 and MySQL 8.0.46. The test service initializes `mockapi_test`; migration tests create disposable per-test databases.
- Full backend Ruff command `ruff check app/`; output `All checks passed!`; exit code 0.
- Frontend job ID 125135632290; Type check, pure-function script tests, and production build all succeeded; exit code 0 for each.
- V2 workflow also ran the generated diagnostics/locale-map consistency check successfully.
- The five previously noted boundary tests (4000-character request boundary, scheme-relative route/boolean ID rejection, duplicate nested JSON keys, non-object JSON root, unterminated JSON fence) are included in the executed 112-test focused suite. The suite also covers dependency cycles/unknown dependencies, malformed and untyped references, duplicate IDs/keys, non-finite and overflowing JSON numbers, oversized output, prototype-path rejection, strict type coercion, and registry authorization policy.
- Phase 1 introduces no database schema or migration. Migration upgrade/downgrade testing is therefore not applicable to this phase; it remains mandatory for the schema-changing durable-workflow phase.

### Gate A — adversarial audit update

Status remains **PENDING**. This implementation session has inspected planner,
contracts, registry and focused tests, but has not completed the required
read-only adversarial audit record.
No claim of Gate A PASS is made.

Preliminary checks with no confirmed exploitable finding so far:
- Planner prompt explicitly marks request/context untrusted and only supplies the
  frozen server-generated tool manifest.
- Page context is reduced to allowlisted integer IDs and a root route; query,
  fragment, host and arbitrary keys are not forwarded.
- JSON parser rejects duplicate object keys, non-finite values, oversized input,
  invalid fences, and malformed contract payloads.
- Plan graph rejects duplicate/unknown step IDs, self-dependencies, cycles, and
  output references without a declared dependency.
- Step output references use a restricted pointer grammar and reject prototype
  traversal tokens.
- Registry review is schema-based and does not execute proposed tools; write
  descriptors require explicit grant/approval policy.

These are observations, not a complete threat-model pass. Remaining audit work
includes end-to-end authorization/tenant isolation at runtime, resource exhaustion
and nested JSON adversarial inputs, concurrency/idempotency/cancellation (owned by
later runtime phases), and confirming no executor can be reached before workflow
approval.

### Gate C — historical heading (superseded; same-session second pass)

Status at the time of this historical evidence refresh was **PENDING/BLOCKED**. Under the later process correction, the same GPT-6 session performs and documents a fresh second pass on exact SHA
`891fe93b`, this evidence record, and the complete diff before Phase 1 can be marked
DONE. This is explicitly not an independent review.

### Current decision

Phase 1 remains **BLOCKED** because Gates A and C are not PASS. Phase 2 remains
NOT STARTED. No Phase 2 implementation is authorized by this evidence refresh.


---

## Evidence refresh — 2026-11-02, current candidate `2d7916a1961e6dc1af2b35c518253b257f9d8259`

This refresh supersedes the older `891fe93b` evidence for claims about the
current feature-branch head. Historical full-suite results remain attributable
only to `891fe93b`.

### Current CI evidence

- V2 workflow run 41407686422:
  https://github.com/xm928042/Ww-MockPlatfrom/actions/runs/41407686422
  - SHA: `2d7916a1961e6dc1af2b35c518253b257f9d8259`
  - `phase-1-contracts` job 125153346693: success.
  - Environment: GitHub Actions Linux runner, Python 3.13.17, MySQL 8.0.46.
  - Ruff V2 lint, generated diagnostics/locale-map checks, and
    `pytest -q tests/test_ai_assistant_v2_planner.py` all succeeded.
  - Focused pytest: **112 passed in 4.47s**, zero failures/skips; exit code 0.
  - `backend-regression` was **skipped** on this push by the intentional
    fast-push policy; no full-suite pass is claimed for this SHA.
- Ordinary CI run 41407686316:
  https://github.com/xm928042/Ww-MockPlatfrom/actions/runs/41407686316
  - Backend fast checks succeeded: Ruff, diagnostics/locale maps, compileall.
  - Frontend typecheck, script tests, and production build succeeded.
  - This workflow does not execute the full backend pytest suite.
- The previous full backend result (5951 passed, 17 skipped) remains valid only
  for SHA `891fe93b`; it must not be represented as current-SHA regression
  evidence.

### Gate A — implementation-session adversarial audit progress

Reviewer/model: GPT-6, current implementation session. This is an in-progress
read-only audit, not an independent Gate C review.

Files inspected at current candidate SHA:
- `backend/app/services/ai_assistant/v2/contracts.py`
- `backend/app/services/ai_assistant/v2/planner.py`
- `backend/app/services/ai_assistant/v2/registry.py`
- `backend/tests/test_ai_assistant_v2_planner.py`
- `.codex/AI_ASSISTANT_V2_GATES.md`
- Phase 1 review and implementation plan.

Additional verified observations:
- Contract parsing bounds payload length, rejects duplicate JSON keys and
  non-finite floats, validates strict Pydantic models, and wraps validation,
  value and recursion failures as a stable plan-validation error.
- Registry input-model strictness is checked recursively through model
  annotations; nested dictionary value types are considered during clarification
  path validation.
- Registry schema review does not call tool executors. Unexpected custom
  validator exceptions fail closed with a generic error message.
- All write descriptors require per-step approval; create/update additionally
  require matching conversation-grant metadata; delete requires per-action
  authorization metadata and cannot use a conversation grant.
- Tests cover nested models/dictionaries, runtime validator exceptions,
  unknown clarification fields, untyped output refs, approval withholding,
  duplicate keys, malformed refs and graph constraints.

No confirmed exploitable finding has been established in this review slice.
This is not yet a Gate A PASS: the full threat-model review, including caller-side
authorization and execution-path reachability, still needs inspection. The
current phase-1 code is a contracts/registry foundation; runtime authorization,
tenant isolation, TOCTOU, idempotency, retries and cancellation cannot be
certified by these files alone and remain later-phase acceptance requirements.

### Current gate disposition

- Gate A: **PENDING** — implementation-session audit in progress.
- Gate B: **PENDING** — current-SHA focused and frontend/fast CI passed, but
  full backend regression has not run on this SHA.
- Gate C: **PENDING** — same-session second-pass review not yet recorded; it is not an independent review.
- Phase 1: **BLOCKED**; Phase 2 remains NOT STARTED.
- Branch comparison at this candidate: feature branch is 98 commits ahead and
  39 behind `m1-foundation`; merge conflict/divergence resolution remains
  outstanding and must be revalidated before merge.


### CI completion refresh — 2026-11-02, SHA `b14d3176d5d8beed53b4bb97661e2331feae0d15`

The previously in-progress runs have now completed:

- V2 run 41409478578, job 125158980680 (`phase-1-contracts`): success.
  - Python 3.13.17; MySQL 8.0.46 service.
  - `ruff check app/services/ai_assistant/v2 tests/test_ai_assistant_v2_planner.py`:
    `All checks passed!`, exit code 0.
  - `pytest -q tests/test_ai_assistant_v2_planner.py`: **112 passed in
    4.72s**, no failures or skips, exit code 0.
  - backend-regression job skipped under the fast-push policy.
- CI run 41409478641:
  - backend Ruff, generated diagnostics/locale-map checks and compile check: success.
  - frontend type check, script tests and production build: success.
- Pytest emitted a non-fatal pytest-asyncio deprecation warning because
  `asyncio_default_fixture_loop_scope` is not explicitly configured. It did not
  affect the exit code or test count; consider setting it explicitly in a
  dedicated maintenance change.

Gate B remains PENDING for full Phase 1 acceptance on this SHA because the
full backend regression suite was skipped. The 5951-pass historical result
belongs to `891fe93b`, not this SHA.


---

## Adversarial finding A-01 — clarification paths below `Any` (fixed; CI pending)

**Severity:** Medium (schema-integrity / clarification-target validation).

**Affected code:** `backend/app/services/ai_assistant/v2/registry.py`,
`_annotation_field_path_exists`.

**Finding:** The previous implementation treated `typing.Any` as an
unbounded nested schema. For an input field such as
`metadata: dict[str, Any]`, a planner could claim a clarification target such
as `input.metadata.owner.name`. The declared schema only guarantees the
dynamic key `owner`; it does not declare an object with a `name` field.
This weakened the contract that clarification paths must resolve against the
tool's declared input schema.

**Fix committed:** `841f1146` makes `Any` a terminal annotation and permits
only the dynamic dictionary key itself. Unparameterized `dict` is likewise
limited to one dynamic key rather than arbitrary descendants. Existing
typed nested dictionaries and nested Pydantic models continue to resolve
through their declared value/field types.

**Regression test:** `ea6f614f` adds
`test_registry_does_not_treat_any_dictionary_values_as_nested_schemas`,
which verifies that `input.metadata.owner` remains valid while
`input.metadata.owner.name` is rejected.

**Verification:** Awaiting CI for the updated code/test commits. No claim of
test pass is made until the workflow result is inspected.

**Disposition:** Fixed in source; Gate A remains in progress pending broader
review of the entire input-validation and authorization boundary.


## Evidence refresh — candidate `e981efcaba9d79e5af3dedd8c8fe95dcfe32e4ea`

- V2 workflow run `41410483225`, job `125162163827`: **success**.
  `ruff check app/services/ai_assistant/v2 tests/test_ai_assistant_v2_planner.py`
  passed; `pytest -q tests/test_ai_assistant_v2_planner.py` reported
  **113 passed in 4.58s** (Python 3.13.17, MySQL 8.0.46).
  pytest-asyncio emitted a non-fatal fixture-loop-scope deprecation warning.
  Backend-regression was skipped by the configured fast-push policy.
- Ordinary CI run `41410483125`: backend and frontend jobs both **success**.
  Backend Ruff, generated diagnostics/locale-map checks and compile check passed.
  Frontend typecheck, script tests and production build passed.
- A-01 regression test is included in the 113 passing tests.
- Gate B is still PENDING because full backend regression and isolated migration
  upgrade/downgrade have not been demonstrated on this candidate.
- Gate A remains in progress; Gate C remains pending a documented same-session second-pass review; no independent reviewer is assumed.
  Phase 1 remains BLOCKED; no phase transition is approved.


## Caller-path and legacy write-boundary review — 2026-11-02

Reviewed the global assistant router, legacy assistant router, conversation
ownership service, grant service, confirmation-token consumer, project
authorization dependencies, and write-action paths for template, SQL, undo,
and delete operations.

### Evidence observed

- Global assistant stream binds conversations through
  `get_owned_conversation(conversation_id, user_id)`; action endpoints use
  `_conversation_of` before proceeding.
- Project-scoped writes resolve the resource's project and call
  `assert_member_strict`; this rejects public-project visitors and
  viewer-only members, while allowing owners, write-capable members, and
  explicitly audited global-admin takeover.
- Write services independently re-check the exact
  user/conversation/project/capability/action grant tuple. Delete is excluded
  from durable grants and requires a one-time confirmation token.
- Confirmation tokens are signed, time-limited, bound to payload/context
  digests, and consumed through a persisted token-use row. Consumption commits
  separately so business rollback cannot make a token reusable.
- Template/SQL/delete paths re-read under row locks after token consumption
  and compare pre-images or impact snapshots before mutation. Undo paths lock
  targets and compare current state with the applied snapshot.

### Disposition

No confirmed authorization bypass was established in these inspected legacy
caller paths. This is a scoped review result, not blanket security approval:
concurrency behavior still depends on database isolation, lock coverage, and
cascade implementation, requiring targeted integration tests. Legacy routes
are not evidence that the V2 planner/registry has an execution runtime. V2
runtime authorization, tenant binding, output-reference resolution,
idempotency, pause/cancel and recovery remain unimplemented/unverified.

Gate A remains PENDING until the complete V2 threat model and all relevant
callers are reviewed. Gate B remains PENDING pending full backend regression
and isolated migration upgrade/downgrade evidence. Gate C remains pending a documented same-session second-pass review.


## Review-process correction — 2026-11-02

The earlier requirement for a separate GPT-6+ session/subagent was not executable
in this web workflow and is superseded. The implementation, adversarial audit,
test-engineering acceptance, and structured second-pass review are performed by
the current GPT-6 session in distinct, recorded passes. Gate C is explicitly a
same-session second pass, **not independent** and not third-party assurance.
No claim of independent review may be made. This correction changes the review
process only; it does not waive any code-audit, test, exact-SHA, or phase-transition
gate, and it does not convert any pending gate to PASS.
